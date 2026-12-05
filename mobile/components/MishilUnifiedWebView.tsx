import React, { useRef, useCallback, useState, useEffect } from 'react';
import {
  View,
  StyleSheet,
  ActivityIndicator,
  Text,
  Pressable,
  StatusBar,
  Platform,
  BackHandler,
  AppState,
  AppStateStatus,
  Linking,
  NativeModules,
} from 'react-native';
import { WebView, WebViewMessageEvent } from 'react-native-webview';
import * as Haptics from 'expo-haptics';
import * as ExpoLinking from 'expo-linking';
import * as Notifications from 'expo-notifications';
import Constants from 'expo-constants';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  initRevenueCat,
  purchasePackage,
  restorePurchases,
  getOfferings,
  getCachedOrFetchOfferings,
  invalidateOfferingsCache,
  hasActiveEntitlement,
  PRO_ENTITLEMENT_ID,
  setPreferredAbVariant,
  getPreferredAbVariant,
  assignDeterministicAbVariant,
  selectPackageForPlan,
  PreferredAbVariant,
} from '../features/subscription/revenuecat';
import * as nativeAudio from '../features/audio/nativeAudioPlayer';
import * as nativeLiveSleep from '../features/sleep/nativeLiveSleep';
import * as MishilLockScreen from '../modules/mishil-lockscreen/src';
import { OFFLINE_HTML } from '../features/webview/offlineHtml.generated';
import {
  syncCareNotifications,
  cancelAllCareNotifications,
  getStoredNotificationSettings,
  saveStoredNotificationSettings,
  triggerImmediateCampaignNotification,
  ensureCampaignNotificationHandlerConfigured,
  ensureAndroidCampaignChannelConfigured,
  claimCampaignNotificationTapIfUnhandled,
  markCampaignNotificationTapAcked,
  normalizeCampaignCtaAction,
  CampaignCtaAction,
  normalizeCareLang,
  CareLang,
} from '../features/notifications/careNotificationEngine';
import {
  syncSweetSpotNotification,
  cancelSweetSpotNotification,
  extractSweetSpotTapFromResponse,
} from '../features/notifications/sweetSpotNotificationEngine';
import {
  UNIVERSAL_BRIDGE_VERSION,
  UniversalNotificationRoute,
  UniversalSyncResult,
  syncUniversalNotificationGroup,
  cancelUniversalNotificationGroup,
  claimUniversalNotificationTap,
} from '../features/notifications/universalNotificationBridge';
import { storage, APP_LANG_KEY } from '../lib/storage';
import { triggerNativeStoreReview, NATIVE_REVIEW_STORAGE_KEY } from '../features/review/storeReviewService';
import { isSleepDeepLink, extractFamilyInviteCodeFromDeepLink } from '../app/+native-intent';
import {
  initMetaSdkAndActivateApp,
  logMetaOnboardingCompleted,
  logMetaSubscriptionPurchase,
  getMetaAttributionIdentifiers,
} from '../features/analytics/metaAppEvents';

function getSystemLocale(): string {
  try {
    const nm: any = NativeModules;
    const iosLocale =
      nm?.SettingsManager?.settings?.AppleLanguages?.[0] ||
      nm?.SettingsManager?.settings?.AppleLocale;
    const androidLocale = nm?.I18nManager?.localeIdentifier;
    const nativeLoc = Platform.OS === 'ios' ? iosLocale : androidLocale;
    if (typeof nativeLoc === 'string' && nativeLoc.trim().length > 0) {
      return nativeLoc.trim().replace(/_/g, '-');
    }
    return Intl.DateTimeFormat().resolvedOptions().locale || 'tr-TR';
  } catch {
    return 'tr-TR';
  }
}

const DEVICE_LOCALE = getSystemLocale();
const DEVICE_LANG: CareLang = normalizeCareLang(DEVICE_LOCALE);

// Native sürüm bilgisini WebView'e sayfa yüklenmeden önce enjekte et (Settings sürüm rozeti + changelog dinamik)
const APP_VERSION = Constants.expoConfig?.version ?? '0.0.0';
const APP_BUILD =
  Platform.OS === 'ios'
    ? (Constants.expoConfig?.ios?.buildNumber ?? '0')
    : String(Constants.expoConfig?.android?.versionCode ?? '0');

// Railway canlı URL — Versiyon parametresi (?v=...) ile iOS WKWebView agresif önbelleği (cache) kırılır!
const MISHIL_WEB_ORIGIN = 'https://mishil-production.up.railway.app';
const MISHIL_WEB_URL = `${MISHIL_WEB_ORIGIN}/app?v=${APP_VERSION}_b${APP_BUILD}`;
const INJECT_APP_META = `
  window.__MISHIL_APP__ = {
    version: ${JSON.stringify(APP_VERSION)},
    build: ${JSON.stringify(APP_BUILD)},
    platform: ${JSON.stringify(Platform.OS)},
    deviceLocale: ${JSON.stringify(DEVICE_LOCALE)},
    deviceLang: ${JSON.stringify(DEVICE_LANG)},
    native: true
  };
  window.MishilNative = window.MishilNative || {};
  window.MishilNative.isNative = true;
  window.MishilNative.audioBridge = true;
  window.MishilNative.storeReviewBridge = true;
  window.MishilNative.quotaBridge = true;
  window.MishilNative.quotasHydrated = false;
  window.MishilNative.liveSleepBridge = true;
  window.MishilNative.nursingLockScreenV2 = true;
  window.MishilNative.introEligibilityBridge = true;
  window.MishilNative.campaignPushBridge = true;
  window.MishilNative.sweetSpotAlertBridge = true;
  window.MishilNative.universalNotifBridge = true;
  window.MishilNative.universalNotifBridgeVersion = ${UNIVERSAL_BRIDGE_VERSION};
  true;
`;

// Sayfa bu süre içinde yüklenmezse (Railway cold-start / zayıf şebeke) hızlıca çevrimdışı yedeğe veya hata ekranına düş
const LOAD_TIMEOUT_MS = 12000;
// Kullanıcı dokunmadan sessizce kaç kez yeniden denensin (cold-start toleransı — uzun bekleme yerine hızlı OFFLINE_HTML geçişi)
const MAX_AUTO_RETRY = 1;
// Çevrimdışı moddayken uzak sürüme yeniden bağlanma denemesi aralığı
const RECONNECT_PROBE_MS = 20000;
// Gömülü çevrimdışı sürüm kullanılabilir mi (EAS'te kaynak yoksa boş kalabilir)
const HAS_OFFLINE_HTML = typeof OFFLINE_HTML === 'string' && OFFLINE_HTML.length > 500;

type Status = 'loading' | 'ready' | 'error';

/**
 * MishilUnifiedWebView
 *
 * Tekil Kod Tabanı Mimarisi:
 * - public/app.html (Railway) → tek kaynak, tüm UI burada
 * - Bu bileşen sadece native kapasiteleri köprüler:
 *   IAP (RevenueCat/Google Play), haptik, mikrofon izni
 *
 * Dayanıklılık: uygulama %100 uzak URL'e bağımlı olduğu için WebView render
 * sürecinin çökmesi, TLS/şebeke hatası veya Railway soğuk başlangıcı durumunda
 * kullanıcıyı boş/siyah ekranda bırakmadan otomatik + manuel yeniden deneme sağlar.
 */
export default function MishilUnifiedWebView() {
  const webviewRef = useRef<WebView>(null);
  const [status, setStatus] = useState<Status>('loading');
  // Uzak sürüm tekrar tekrar başarısız olduğunda gömülü app.html'e düşülür
  const [useOffline, setUseOffline] = useState(false);
  const [appLang, setAppLang] = useState<CareLang>(DEVICE_LANG);
  const appLangRef = useRef<CareLang>(DEVICE_LANG);
  const retryCountRef = useRef(0);
  const autoRetryTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const watchdogTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setInterval> | null>(null);
  // Satın alma akışı devam ederken arka plan kontrollerinin araya girip lisansı ezmesini önleyen işlem kilidi
  const isPurchaseInProgressRef = useRef(false);
  const purchaseStartedAtRef = useRef(0);
  const statusRef = useRef<Status>('loading');
  const pendingSleepDeepLinkRef = useRef(false);
  const pendingInviteCodeRef = useRef<string | null>(null);
  const pendingUniversalRouteRef = useRef<UniversalNotificationRoute | null>(null);
  const pendingCampaignTapQueueRef = useRef<Array<{ pulseId: string; ctaAction: CampaignCtaAction; dedupKey: string }>>([]);

  const isPurchaseLockActive = useCallback(() => {
    if (!isPurchaseInProgressRef.current) return false;
    // 3D Secure / kart ekleme için 2 dk (120sn) tolerans (app.html PURCHASE_SAFETY_UNLOCK_MS=120000 ile birebir hizalı); aşılırsa kendini iyileştirir
    if (purchaseStartedAtRef.current > 0 && Date.now() - purchaseStartedAtRef.current > 120000) {
      isPurchaseInProgressRef.current = false;
      purchaseStartedAtRef.current = 0;
      return false;
    }
    return true;
  }, []);

  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  const updateNativeLang = useCallback((rawLang?: string | null) => {
    const norm = normalizeCareLang(rawLang || DEVICE_LANG);
    appLangRef.current = norm;
    setAppLang(norm);
    void storage.setAppLang(norm);
    return norm;
  }, []);

  useEffect(() => {
    storage.getAppLang().then((saved) => {
      if (saved) {
        appLangRef.current = saved;
        setAppLang(saved);
      }
    }).catch(() => {});
  }, []);

  const clearTimers = () => {
    if (autoRetryTimer.current) { clearTimeout(autoRetryTimer.current); autoRetryTimer.current = null; }
    if (watchdogTimer.current) { clearTimeout(watchdogTimer.current); watchdogTimer.current = null; }
  };

  const stopReconnectProbe = () => {
    if (reconnectTimer.current) { clearInterval(reconnectTimer.current); reconnectTimer.current = null; }
  };

  // RevenueCat başlatma + kampanya bildirim işleyicisi + native ses motoru temizliği
  useEffect(() => {
    ensureCampaignNotificationHandlerConfigured();
    if (Platform.OS === 'android') {
      void ensureAndroidCampaignChannelConfigured();
    }
    initRevenueCat().catch(() => {});
    void nativeLiveSleep.reconcileNativeLiveSleepOnLaunch();
    return () => {
      clearTimers();
      stopReconnectProbe();
      void nativeAudio.shutdown();
    };
  }, []);

  // Çevrimdışı moddayken uzak sürüme sessizce yeniden bağlanmayı dener.
  // Başarılıysa source {uri}'ye döner; onLoadStart watchdog'u yeniden kurar.
  const startReconnectProbe = useCallback(() => {
    stopReconnectProbe();
    reconnectTimer.current = setInterval(async () => {
      try {
        const res = await fetch(MISHIL_WEB_URL, { method: 'HEAD', cache: 'no-store' as RequestCache });
        if (res && res.ok) {
          stopReconnectProbe();
          retryCountRef.current = 0;
          setStatus('loading');
          setUseOffline(false);
        }
      } catch {
        // hâlâ erişilemiyor — bir sonraki denemeyi bekle
      }
    }, RECONNECT_PROBE_MS);
  }, []);

  // Native ses durumunu web'e bildir (mini player UI senkronu)
  const sendAudioState = useCallback((s: nativeAudio.AudioState & { previewElapsedMs?: number }) => {
    const previewLine = typeof s.previewElapsedMs === 'number'
      ? `, previewElapsedMs: ${Math.max(0, Math.round(s.previewElapsedMs))}`
      : '';
    webviewRef.current?.injectJavaScript(`
      (function(){
        window.dispatchEvent(new MessageEvent('message', {
          data: JSON.stringify({ type: 'AUDIO_STATE', playing: ${s.playing ? 'true' : 'false'},
            id: ${s.id ? `'${String(s.id).replace(/[^a-z0-9_]/gi, '')}'` : 'null'},
            reason: '${s.reason || 'user'}'${previewLine} })
        }));
        true;
      })();
    `);
  }, []);

  // Native ses + canlı uyku durumunu WebView'a tek pakette gönder (REQUEST_LOCKSCREEN_SYNC yanıtı / AppState sync)
  const sendLockscreenStateSync = useCallback(async () => {
    try {
      const nativeState = await MishilLockScreen.getLockScreenState();
      webviewRef.current?.injectJavaScript(`
        (function(){
          window.dispatchEvent(new MessageEvent('message', {
            data: JSON.stringify({ type: 'LOCKSCREEN_STATE_SYNC', state: ${JSON.stringify(nativeState)} })
          }));
          true;
        })();
      `);
    } catch {}
  }, []);

  // Kilit ekranı Canlı Uyku Etkinliği / bildirimi (misilbaby://sleep) tıklandığında WebView'i yeniden yüklemeden MışılSpot'a odakla
  const focusSleepViewInWebView = useCallback((inviteCode?: string | null) => {
    void nativeLiveSleep.reconcileNativeLiveSleepOnLaunch().then(() => sendLockscreenStateSync());
    const cleanCode = inviteCode && /^[A-Z0-9-]{4,12}$/.test(inviteCode) ? inviteCode : null;
    const inviteLine = cleanCode
      ? `if (typeof window.applyIncomingFamilyInviteCode === 'function') { window.applyIncomingFamilyInviteCode(${JSON.stringify(cleanCode)}); }`
      : '';
    webviewRef.current?.injectJavaScript(`
      (function(){
        try {
          ${inviteLine}
          var onbDone = localStorage.getItem('mishil_onboarding_completed') === 'true';
          if (onbDone && !${cleanCode ? 'true' : 'false'}) {
            if (typeof switchTab === 'function') switchTab('home');
            if (typeof switchHomeSegment === 'function') switchHomeSegment('sweetspot');
            if (typeof loadBabyProfile === 'function') loadBabyProfile();
            if (typeof renderAllViews === 'function') renderAllViews();
          }
        } catch (e) {}
        true;
      })();
    `);
  }, [sendLockscreenStateSync]);

  // Evrensel bildirim tıklamasında yalnızca allowlist içindeki sabit sekme/görünüm rotalarına yönlendir
  const focusRouteInWebView = useCallback((route: UniversalNotificationRoute) => {
    let navScript = `if (typeof switchTab === 'function') switchTab('home');`;
    switch (route) {
      case 'sweetspot':
        navScript = `if (typeof switchTab === 'function') switchTab('home'); if (typeof switchHomeSegment === 'function') switchHomeSegment('sweetspot');`;
        break;
      case 'timeline':
        navScript = `if (typeof switchTab === 'function') switchTab('home'); if (typeof switchHomeSegment === 'function') switchHomeSegment('timeline');`;
        break;
      case 'family':
        navScript = `if (typeof switchTab === 'function') switchTab('home'); if (typeof window.openFamilyQuickHub === 'function') window.openFamilyQuickHub();`;
        break;
      case 'sounds':
      case 'coach':
      case 'analytics':
      case 'settings':
      case 'home':
        navScript = `if (typeof switchTab === 'function') switchTab('${route}');`;
        break;
    }
    webviewRef.current?.injectJavaScript(`
      (function(){
        try {
          var onbDone = localStorage.getItem('mishil_onboarding_completed') === 'true';
          if (onbDone) {
            ${navScript}
          }
        } catch (e) {}
        true;
      })();
    `);
  }, []);

  const sendUniversalNotifResult = useCallback((requestId: unknown, result: UniversalSyncResult) => {
    if (typeof requestId !== 'string' || !/^[a-zA-Z0-9_-]{1,64}$/.test(requestId)) return;
    webviewRef.current?.injectJavaScript(`
      (function(){
        try {
          window.dispatchEvent(new MessageEvent('message', {
            data: JSON.stringify({ type: 'UNIVERSAL_NOTIF_RESULT', requestId: ${JSON.stringify(requestId)}, result: ${JSON.stringify(result)} })
          }));
        } catch (e) {}
        true;
      })();
    `);
  }, []);

  useEffect(() => {
    let lastHandledAt = 0;
    const handleIncomingDeepLink = (url?: string | null) => {
      const inviteCode = extractFamilyInviteCodeFromDeepLink(url);
      const isSleep = isSleepDeepLink(url);
      if (!isSleep && !inviteCode) return;
      const now = Date.now();
      if (now - lastHandledAt < 500) return;
      lastHandledAt = now;
      if (statusRef.current === 'ready') {
        focusSleepViewInWebView(inviteCode);
      } else {
        if (isSleep) pendingSleepDeepLinkRef.current = true;
        if (inviteCode) pendingInviteCodeRef.current = inviteCode;
      }
    };

    try {
      const syncInitial = typeof ExpoLinking.getLinkingURL === 'function' ? ExpoLinking.getLinkingURL() : null;
      if (syncInitial) {
        handleIncomingDeepLink(syncInitial);
      }
    } catch {}

    Linking.getInitialURL()
      .then((initialUrl) => handleIncomingDeepLink(initialUrl))
      .catch(() => {});

    const expoSub = ExpoLinking.addEventListener('url', (evt) => {
      handleIncomingDeepLink(evt?.url);
    });
    const rnSub = Linking.addEventListener('url', (evt) => {
      handleIncomingDeepLink(evt?.url);
    });

    return () => {
      expoSub.remove();
      rnSub.remove();
    };
  }, [focusSleepViewInWebView]);

  const dispatchCampaignTapToWebView = useCallback((pulseId: string, ctaAction: CampaignCtaAction | string, dedupKey?: string) => {
    const cleanPulseId = String(pulseId || '').trim();
    if (!cleanPulseId) return;
    const cleanCta = normalizeCampaignCtaAction(ctaAction);
    const cleanDedupKey = String(dedupKey || cleanPulseId).trim();
    webviewRef.current?.injectJavaScript(`
      (function(){
        try {
          if (typeof window.handleNativeCampaignNotificationTap === 'function') {
            window.handleNativeCampaignNotificationTap(${JSON.stringify(cleanPulseId)}, ${JSON.stringify(cleanCta)}, ${JSON.stringify(cleanDedupKey)});
          } else if (${JSON.stringify(cleanCta)} === 'family_invite' && typeof window.openFamilyQuickHub === 'function') {
            window.openFamilyQuickHub();
            if (window.ReactNativeWebView && typeof window.ReactNativeWebView.postMessage === 'function') {
              window.ReactNativeWebView.postMessage(JSON.stringify({
                type: 'CAMPAIGN_TAP_ACK',
                payload: { pulseId: ${JSON.stringify(cleanPulseId)}, dedupKey: ${JSON.stringify(cleanDedupKey)} }
              }));
            }
          }
        } catch (e) {}
        true;
      })();
    `);
  }, []);

  // Kurucu Kokpiti kampanya push bildirimi tıklama dinleyicisi (canlı + soğuk başlangıç)
  useEffect(() => {
    const handleNotificationResponse = async (response: any) => {
      try {
        if (extractSweetSpotTapFromResponse(response)) {
          if (typeof Notifications.clearLastNotificationResponseAsync === 'function') {
            void Notifications.clearLastNotificationResponseAsync().catch(() => {});
          }
          if (statusRef.current === 'ready') {
            focusSleepViewInWebView();
          } else {
            pendingSleepDeepLinkRef.current = true;
          }
          return;
        }
        const univTap = claimUniversalNotificationTap(response);
        if (univTap) {
          if (typeof Notifications.clearLastNotificationResponseAsync === 'function') {
            void Notifications.clearLastNotificationResponseAsync().catch(() => {});
          }
          if (univTap.shouldHandle) {
            if (statusRef.current === 'ready') {
              focusRouteInWebView(univTap.targetTab);
            } else {
              pendingUniversalRouteRef.current = univTap.targetTab;
            }
          }
          return;
        }
        const claim = await claimCampaignNotificationTapIfUnhandled(response);
        if (!claim.shouldHandle || !claim.pulseId || !claim.ctaAction) return;
        const tapItem = {
          pulseId: claim.pulseId,
          ctaAction: claim.ctaAction,
          dedupKey: claim.dedupKey || claim.pulseId,
        };
        if (statusRef.current === 'ready') {
          dispatchCampaignTapToWebView(tapItem.pulseId, tapItem.ctaAction, tapItem.dedupKey);
        } else {
          if (
            !pendingCampaignTapQueueRef.current.some(
              (x) => x.dedupKey === tapItem.dedupKey || x.pulseId === tapItem.pulseId
            )
          ) {
            pendingCampaignTapQueueRef.current.push(tapItem);
          }
        }
      } catch {}
    };

    if (typeof Notifications.getLastNotificationResponseAsync === 'function') {
      Notifications.getLastNotificationResponseAsync()
        .then((lastResp) => {
          if (lastResp) {
            void handleNotificationResponse(lastResp);
          }
        })
        .catch(() => {});
    }

    let sub: { remove: () => void } | null = null;
    if (typeof Notifications.addNotificationResponseReceivedListener === 'function') {
      sub = Notifications.addNotificationResponseReceivedListener((resp) => {
        void handleNotificationResponse(resp);
      });
    }

    return () => {
      if (sub && typeof sub.remove === 'function') {
        sub.remove();
      }
    };
  }, [dispatchCampaignTapToWebView, focusSleepViewInWebView, focusRouteInWebView]);

  // Android geri tuşu — WebView geçmişinde geri git
  useEffect(() => {
    const onBack = () => {
      if (status === 'error') {
        // Hata ekranındayken geri tuşu = yeniden dene
        doRetry();
        return true;
      }
      if (webviewRef.current) {
        webviewRef.current.goBack();
        return true; // event tüketildi
      }
      return false;
    };
    const sub = BackHandler.addEventListener('hardwareBackPress', onBack);
    return () => sub.remove();
  }, [status]);

  // Yükleme başladığında watchdog kur — sonsuz spinner'ı engelle
  const armWatchdog = useCallback(() => {
    if (watchdogTimer.current) clearTimeout(watchdogTimer.current);
    watchdogTimer.current = setTimeout(() => {
      setStatus((s) => (s === 'ready' ? s : 'error'));
    }, LOAD_TIMEOUT_MS);
  }, []);

  const onLoadStart = useCallback(() => {
    setStatus((s) => (s === 'ready' ? s : 'loading'));
    armWatchdog();
  }, [armWatchdog]);

  const getPlanFromCustomerInfo = (customerInfo: any): 'yearly' | 'monthly' => {
    try {
      const ent = customerInfo?.entitlements?.active?.[PRO_ENTITLEMENT_ID] || customerInfo?.entitlements?.active?.['mışıl_baby_pro'];
      const prodId = ent?.productIdentifier || (Array.isArray(customerInfo?.activeSubscriptions) && customerInfo.activeSubscriptions[0]) || '';
      const lower = String(prodId).toLowerCase().trim();
      if (lower.includes('year') || lower.includes('annual') || lower === 'misil' || lower.startsWith('misil:')) return 'yearly';
      return 'monthly';
    } catch {
      return 'monthly';
    }
  };

  // ADIM 4 — Native tarafta CANLI lisans doğrulaması.
  // RevenueCat customerInfo'daki gerçek hak durumunu WebView localStorage'ına yazar.
  // Satın alma sheet'i açıkken veya işlem devam ederken (isPurchaseInProgressRef) KESİNLİKLE çalışmaz!
  const syncEntitlementToWebView = useCallback(async () => {
    if (isPurchaseInProgressRef.current) return;
    try {
      const ready = await initRevenueCat();
      if (!ready) return; // anahtarsız / mock mod — abonelik bayrağını değiştirme
      const Purchases = require('react-native-purchases').default;
      let customerInfo = await Purchases.getCustomerInfo();
      let active = hasActiveEntitlement(customerInfo);
      if (!active && Platform.OS === 'android' && typeof Purchases.syncPurchases === 'function') {
        try {
          const lastSyncRaw = await AsyncStorage.getItem('@mishil_android_rc_sync_ts');
          const lastSyncMs = lastSyncRaw ? parseInt(lastSyncRaw, 10) : 0;
          if (!lastSyncMs || Date.now() - lastSyncMs > 24 * 3600 * 1000) {
            await AsyncStorage.setItem('@mishil_android_rc_sync_ts', String(Date.now()));
            await Purchases.syncPurchases();
            customerInfo = await Purchases.getCustomerInfo();
            active = hasActiveEntitlement(customerInfo);
          }
        } catch (_syncErr) {}
      }
      const detectedPlan = active ? getPlanFromCustomerInfo(customerInfo) : null;
      if (!active) {
        void AsyncStorage.removeItem('@mishil_subscription_plan');
      }
      const activeEnts = customerInfo?.entitlements?.active || {};
      const firstEntKey = Object.keys(activeEnts)[0];
      const firstEnt = activeEnts[PRO_ENTITLEMENT_ID] || activeEnts['mışıl_baby_pro'] || (firstEntKey ? activeEnts[firstEntKey] : null);
      if (active) {
        void AsyncStorage.setItem('@mishil_subscription_active', 'true');
        void AsyncStorage.setItem('@mishil_has_ever_subscribed', '1');
      } else {
        void AsyncStorage.setItem('@mishil_subscription_active', 'false');
        const [, rawFamPlan] = (await AsyncStorage.multiGet(['@mishil_subscription_plan']))[0] || ['', null];
        if (rawFamPlan !== 'family_vip') {
          void cancelAllCareNotifications();
        }
      }
      const subMetaJson = active && firstEnt ? JSON.stringify({
        subscriberId: customerInfo?.originalAppUserId || undefined,
        productId: firstEnt?.productIdentifier || undefined,
        plan: detectedPlan || undefined,
        periodType: firstEnt?.periodType || 'NORMAL',
        store: firstEnt?.store || (Platform.OS === 'android' ? 'PLAY_STORE' : 'APP_STORE'),
        platform: Platform.OS === 'android' ? 'android' : 'ios',
        willRenew: firstEnt?.willRenew !== false,
        originalPurchaseDate: firstEnt?.originalPurchaseDate || undefined,
        expirationDate: firstEnt?.expirationDate || undefined,
      }) : 'null';
      const planLine = detectedPlan
        ? `localStorage.setItem('mishil_subscription_plan', '${detectedPlan}');`
        : '';
      webviewRef.current?.injectJavaScript(`
        (function() {
          try {
            if (${active ? 'true' : 'false'}) {
              localStorage.setItem('mishil_subscription_active', 'true');
              localStorage.setItem('mishil_rc_verified', 'true');
              localStorage.setItem('mishil_has_ever_subscribed', '1');
              localStorage.removeItem('mishil_trial_start');
              localStorage.removeItem('mishil_limited_explore_mode');
              ${planLine}
              window.__MISHIL_SUB_META__ = ${subMetaJson};
              if (typeof window.syncSubscriberToAnalytics === 'function') {
                window.syncSubscriberToAnalytics(window.__MISHIL_SUB_META__);
              }
            } else {
              var isRev = localStorage.getItem('mishil_reviewer_bypass') === '1';
              var isFamVip = localStorage.getItem('mishil_subscription_plan') === 'family_vip' && localStorage.getItem('mishil_family_vip_verified') === '1';
              if (!isRev && !isFamVip) {
                localStorage.setItem('mishil_subscription_active', 'false');
                localStorage.removeItem('mishil_trial_start');
                localStorage.removeItem('mishil_rc_verified');
                localStorage.removeItem('mishil_family_vip_verified');
                localStorage.setItem('mishil_subscription_plan', 'none');
                window.__MISHIL_SUB_META__ = null;
                if (typeof stopAllAudio === 'function') stopAllAudio();
                if (typeof checkOnboardingState === 'function') checkOnboardingState();
              }
            }
            if (typeof loadBabyProfile === 'function') loadBabyProfile();
            if (typeof updateSubscriptionStatusUI === 'function') updateSubscriptionStatusUI();
            if (typeof renderAllViews === 'function') renderAllViews();
          } catch (e) {}
          true;
        })();
      `);
    } catch (e) {
      // Ağ / SDK hatası abonelik durumunu değiştirmemeli — sessiz geç.
    }
  }, []);

  // Uygulama ön plana geldiğinde canlı lisans doğrulaması + 8 saati aşan Live Activity pencere tazelemesi
  // + iOS'ta ilk açılış 1.2sn penceresinde AppState inactive olmuşsa Meta SDK / ATT başlatmasını güvenle tamamla
  useEffect(() => {
    const sub = AppState.addEventListener('change', (next: AppStateStatus) => {
      if (next === 'active' && !isPurchaseLockActive()) {
        if (Platform.OS === 'ios') {
          void initMetaSdkAndActivateApp();
        }
        invalidateOfferingsCache();
        void getOfferings().catch(() => {});
        void syncEntitlementToWebView();
        void nativeLiveSleep.reconcileNativeLiveSleepOnLaunch().then(() => sendLockscreenStateSync());
        if (statusRef.current === 'ready') {
          webviewRef.current?.injectJavaScript(`
            (function() {
              try {
                if (typeof window.syncSweetSpotNotificationToNative === 'function') {
                  window.syncSweetSpotNotificationToNative({ force: true });
                }
              } catch (e) {}
              true;
            })();
          `);
        }
      }
    });
    return () => sub.remove();
  }, [syncEntitlementToWebView, sendLockscreenStateSync, isPurchaseLockActive]);

  // RevenueCat resmi event dinleyicisi: Dekont veya abonelik değiştiğinde reaktif senkronizasyon
  useEffect(() => {
    let listener: ((info: any) => void) | null = null;
    let purchasesModule: any = null;

    (async () => {
      try {
        const ready = await initRevenueCat();
        if (!ready) return;
        purchasesModule = require('react-native-purchases').default;
        listener = (customerInfo: any) => {
          if (isPurchaseInProgressRef.current) return;
          const active = hasActiveEntitlement(customerInfo);
          const detectedPlan = active ? getPlanFromCustomerInfo(customerInfo) : null;
          if (active) {
            void AsyncStorage.setItem('@mishil_subscription_active', 'true');
            void AsyncStorage.setItem('@mishil_has_ever_subscribed', '1');
          } else {
            void AsyncStorage.removeItem('@mishil_subscription_plan');
            void AsyncStorage.setItem('@mishil_subscription_active', 'false');
            void cancelAllCareNotifications();
          }
          const activeEntsL = customerInfo?.entitlements?.active || {};
          const firstEntKeyL = Object.keys(activeEntsL)[0];
          const firstEntL = activeEntsL[PRO_ENTITLEMENT_ID] || activeEntsL['mışıl_baby_pro'] || (firstEntKeyL ? activeEntsL[firstEntKeyL] : null);
          const subMetaJsonL = active && firstEntL ? JSON.stringify({
            subscriberId: customerInfo?.originalAppUserId || undefined,
            productId: firstEntL?.productIdentifier || undefined,
            plan: detectedPlan || undefined,
            periodType: firstEntL?.periodType || 'NORMAL',
            store: firstEntL?.store || (Platform.OS === 'android' ? 'PLAY_STORE' : 'APP_STORE'),
            platform: Platform.OS === 'android' ? 'android' : 'ios',
            willRenew: firstEntL?.willRenew !== false,
            originalPurchaseDate: firstEntL?.originalPurchaseDate || undefined,
            expirationDate: firstEntL?.expirationDate || undefined,
          }) : 'null';
          const planLine = detectedPlan
            ? `localStorage.setItem('mishil_subscription_plan', '${detectedPlan}');`
            : '';
          webviewRef.current?.injectJavaScript(`
            (function() {
              try {
                if (${active ? 'true' : 'false'}) {
                  localStorage.setItem('mishil_subscription_active', 'true');
                  localStorage.setItem('mishil_rc_verified', 'true');
                  localStorage.setItem('mishil_has_ever_subscribed', '1');
                  localStorage.removeItem('mishil_trial_start');
                  localStorage.removeItem('mishil_limited_explore_mode');
                  ${planLine}
                  window.__MISHIL_SUB_META__ = ${subMetaJsonL};
                  if (typeof window.syncSubscriberToAnalytics === 'function') {
                    window.syncSubscriberToAnalytics(window.__MISHIL_SUB_META__);
                  }
                } else {
                  var isRev = localStorage.getItem('mishil_reviewer_bypass') === '1';
                  var isFamVip = localStorage.getItem('mishil_subscription_plan') === 'family_vip' && localStorage.getItem('mishil_family_vip_verified') === '1';
                  if (!isRev && !isFamVip) {
                    localStorage.setItem('mishil_subscription_active', 'false');
                    localStorage.removeItem('mishil_trial_start');
                    localStorage.removeItem('mishil_rc_verified');
                    localStorage.removeItem('mishil_family_vip_verified');
                    localStorage.setItem('mishil_subscription_plan', 'none');
                    if (typeof stopAllAudio === 'function') stopAllAudio();
                    if (typeof checkOnboardingState === 'function') checkOnboardingState();
                  }
                }
                if (typeof loadBabyProfile === 'function') loadBabyProfile();
                if (typeof updateSubscriptionStatusUI === 'function') updateSubscriptionStatusUI();
                if (typeof renderAllViews === 'function') renderAllViews();
              } catch (e) {}
              true;
            })();
          `);
        };
        purchasesModule.addCustomerInfoUpdateListener(listener);
      } catch (e) {}
    })();

    return () => {
      if (listener && purchasesModule && typeof purchasesModule.removeCustomerInfoUpdateListener === 'function') {
        try {
          purchasesModule.removeCustomerInfoUpdateListener(listener);
        } catch (e) {}
      }
    };
  }, []);

  // AsyncStorage'dan profil ve onboarding durumunu WebView localStorage'ına hidrate et (Çift Katmanlı Koruma)
  const hydrateWebViewStorage = useCallback(async () => {
    try {
      const [[, rawProfile], [, rawOnboarding], [, rawPlan], [, rawSavedLang], [, rawReviewLastTs], [, rawEverSub]] = await AsyncStorage.multiGet([
        '@mishil_baby_profile',
        '@mishil_onboarding_completed',
        '@mishil_subscription_plan',
        APP_LANG_KEY,
        NATIVE_REVIEW_STORAGE_KEY,
        '@mishil_has_ever_subscribed',
      ]);

      const resolvedSavedLang = rawSavedLang ? normalizeCareLang(rawSavedLang) : null;
      if (resolvedSavedLang) {
        appLangRef.current = resolvedSavedLang;
        setAppLang(resolvedSavedLang);
      }

      const safeReviewTs = rawReviewLastTs && /^\d+$/.test(String(rawReviewLastTs).trim())
        ? String(rawReviewLastTs).trim()
        : '';

      let deviceQuotas = await storage.getDeviceQuotas();
      if (rawOnboarding === 'true' && !deviceQuotas.onboardedOnce) {
        deviceQuotas = await storage.mergeDeviceQuotas({ onboardedOnce: true });
      } else if (deviceQuotas.onboardedOnce && rawOnboarding !== 'true' && !deviceQuotas.firstSpotUsed) {
        // Uygulama silinip yeniden yüklendiğinde veya kişisel veriler sıfırlandığında 2. kez ücretsiz rapor/ilk uyku açılmasını engelle
        deviceQuotas = await storage.mergeDeviceQuotas({ firstSpotUsed: true });
      }
      const hasAnyQuotaFlag =
        deviceQuotas.onboardedOnce ||
        deviceQuotas.firstSpotUsed ||
        deviceQuotas.freeSoundUsed ||
        deviceQuotas.freeSoundElapsedMs > 0 ||
        deviceQuotas.freeCryUsed ||
        deviceQuotas.freeDadiUsed;

      if (rawProfile || rawOnboarding === 'true' || resolvedSavedLang || safeReviewTs || hasAnyQuotaFlag) {
        let pObj: any = null;
        try { pObj = rawProfile ? JSON.parse(rawProfile) : null; } catch {}
        const nameVal = pObj?.babyName ? String(pObj.babyName).replace(/[\r\n<>]/g, '').trim() : '';
        const bdateVal = pObj?.babyBdate ? String(pObj.babyBdate).replace(/[^0-9-]/g, '').trim() : '';
        const roleVal = pObj?.userRole ? String(pObj.userRole).replace(/[^a-z_]/gi, '').trim() : '';
        const uNameVal = pObj?.userName ? String(pObj.userName).replace(/[\r\n<>]/g, '').trim() : '';
        const planVal = rawPlan ? String(rawPlan).replace(/[^a-z_]/gi, '') : '';
        const shouldHydrateFamilyPlan = planVal === 'family_vip';
        const safeSoundElapsed = Math.max(0, Math.min(60000, Math.round(deviceQuotas.freeSoundElapsedMs || 0)));

        const script = `
          (function() {
            try {
              var modified = false;
              if (window.__MISHIL_APP__) {
                window.__MISHIL_APP__.savedLang = ${JSON.stringify(resolvedSavedLang)};
              }
              ${resolvedSavedLang ? `if (!localStorage.getItem('mishil_lang')) { localStorage.setItem('mishil_lang', ${JSON.stringify(resolvedSavedLang)}); modified = true; }` : ''}
              ${nameVal ? `if (!localStorage.getItem('mishil_baby_name')) { localStorage.setItem('mishil_baby_name', ${JSON.stringify(nameVal)}); modified = true; }` : ''}
              ${bdateVal ? `if (!localStorage.getItem('mishil_baby_bdate')) { localStorage.setItem('mishil_baby_bdate', ${JSON.stringify(bdateVal)}); modified = true; }` : ''}
              ${roleVal ? `if (!localStorage.getItem('mishil_user_role')) { localStorage.setItem('mishil_user_role', ${JSON.stringify(roleVal)}); modified = true; }` : ''}
              ${uNameVal ? `if (!localStorage.getItem('mishil_user_name')) { localStorage.setItem('mishil_user_name', ${JSON.stringify(uNameVal)}); modified = true; }` : ''}
              ${rawOnboarding === 'true' ? `if (!localStorage.getItem('mishil_onboarding_completed')) { localStorage.setItem('mishil_onboarding_completed', 'true'); modified = true; }` : ''}
              ${shouldHydrateFamilyPlan ? `if (!localStorage.getItem('mishil_subscription_plan') && localStorage.getItem('mishil_family_vip_verified') === '1') { localStorage.setItem('mishil_subscription_plan', 'family_vip'); modified = true; }` : ''}
              ${safeReviewTs ? `if (!localStorage.getItem('mishil_native_review_last_ts')) { localStorage.setItem('mishil_native_review_last_ts', '${safeReviewTs}'); }` : ''}
              ${rawEverSub === '1' ? `if (localStorage.getItem('mishil_has_ever_subscribed') !== '1') { localStorage.setItem('mishil_has_ever_subscribed', '1'); modified = true; }` : ''}
              ${deviceQuotas.onboardedOnce ? `if (localStorage.getItem('mishil_device_onboarded_once') !== '1') { localStorage.setItem('mishil_device_onboarded_once', '1'); modified = true; }` : ''}
              ${deviceQuotas.firstSpotUsed ? `if (localStorage.getItem('mishil_first_spot_aha_used') !== '1') { localStorage.setItem('mishil_first_spot_aha_used', '1'); modified = true; }` : ''}
              ${deviceQuotas.freeSoundUsed ? `if (localStorage.getItem('mishil_free_sound_used') !== '1') { localStorage.setItem('mishil_free_sound_used', '1'); modified = true; }` : ''}
              ${safeSoundElapsed > 0 ? `(function(){ var curEl = parseInt(localStorage.getItem('mishil_free_sound_elapsed_ms') || '0', 10) || 0; if (${safeSoundElapsed} > curEl) { localStorage.setItem('mishil_free_sound_elapsed_ms', '${safeSoundElapsed}'); modified = true; } })();` : ''}
              ${deviceQuotas.freeCryUsed ? `if (localStorage.getItem('mishil_free_cry_used') !== '1') { localStorage.setItem('mishil_free_cry_used', '1'); modified = true; }` : ''}
              ${deviceQuotas.freeDadiUsed ? `if (localStorage.getItem('mishil_free_dadi_question_used') !== '1') { localStorage.setItem('mishil_free_dadi_question_used', '1'); modified = true; }` : ''}
              if (modified) {
                if (typeof window.applyLanguage === 'function') window.applyLanguage(localStorage.getItem('mishil_lang') || '${resolvedSavedLang || DEVICE_LANG}');
                if (typeof checkOnboardingState === 'function') checkOnboardingState();
                if (typeof loadBabyProfile === 'function') loadBabyProfile();
                if (typeof updateSubscriptionStatusUI === 'function') updateSubscriptionStatusUI();
                if (typeof renderAllViews === 'function') renderAllViews();
              }
              if (window.MishilNative) window.MishilNative.quotasHydrated = true;
              if (typeof window.syncDeviceQuotasToNative === 'function') {
                window.syncDeviceQuotasToNative();
              }
            } catch (e) {
              if (window.MishilNative) window.MishilNative.quotasHydrated = true;
            }
            true;
          })();
        `;
        webviewRef.current?.injectJavaScript(script);
      } else {
        // Yine de WebView localStorage'da mevcut hak bayrakları varsa SecureStore ile yukarı senkronla
        webviewRef.current?.injectJavaScript(`
          (function() {
            try {
              if (window.MishilNative) window.MishilNative.quotasHydrated = true;
              if (typeof window.syncDeviceQuotasToNative === 'function') window.syncDeviceQuotasToNative();
            } catch (e) {
              if (window.MishilNative) window.MishilNative.quotasHydrated = true;
            }
            true;
          })();
        `);
      }
    } catch (e) {
      webviewRef.current?.injectJavaScript(`
        (function() {
          if (window.MishilNative) window.MishilNative.quotasHydrated = true;
          true;
        })();
      `);
    }
  }, []);

  // Yalnızca BAŞARILI yükleme — hata sonrası tetiklenmez (onLoadEnd aksine)
  const onLoad = useCallback(() => {
    clearTimers();
    retryCountRef.current = 0;
    isPurchaseInProgressRef.current = false;
    purchaseStartedAtRef.current = 0;
    setStatus('ready');
    // Native olduğumuzu web tarafına bildir ve yerel AsyncStorage'daki verileri hidrate et
    void hydrateWebViewStorage().finally(() => {
      if (pendingSleepDeepLinkRef.current || pendingInviteCodeRef.current) {
        const codeToApply = pendingInviteCodeRef.current;
        pendingSleepDeepLinkRef.current = false;
        pendingInviteCodeRef.current = null;
        focusSleepViewInWebView(codeToApply);
      }
      if (pendingUniversalRouteRef.current) {
        const routeToApply = pendingUniversalRouteRef.current;
        pendingUniversalRouteRef.current = null;
        focusRouteInWebView(routeToApply);
      }
      if (pendingCampaignTapQueueRef.current.length > 0) {
        const tapsToApply = pendingCampaignTapQueueRef.current.splice(0, pendingCampaignTapQueueRef.current.length);
        for (const tap of tapsToApply) {
          dispatchCampaignTapToWebView(tap.pulseId, tap.ctaAction, tap.dedupKey);
        }
      }
    });
    webviewRef.current?.injectJavaScript(`
      (function() {
        if (window.MishilNative) {
          window.MishilNative.isNative = true;
          // Ses çalma native tarafa taşındı (arka plan / kilitli ekran).
          // Sorun çıkarsa bu bayrağı false yapmak app.html'i HTMLAudio'ya döndürür.
          window.MishilNative.audioBridge = true;
          window.MishilNative.storeReviewBridge = true;
          window.MishilNative.quotaBridge = true;
          window.MishilNative.liveSleepBridge = true;
          window.MishilNative.sweetSpotAlertBridge = true;
          window.MishilNative.universalNotifBridge = true;
          window.MishilNative.universalNotifBridgeVersion = ${UNIVERSAL_BRIDGE_VERSION};
        }
        true;
      })();
    `);
    // ADIM 4 — her başarılı yüklemede canlı lisans doğrulaması yap.
    void syncEntitlementToWebView();
    void sendLockscreenStateSync();

    // Meta App Events & iOS 14.5+ ATT/SKAdNetwork başlatması:
    // Soğuk açılışta izin çakışması olmaması için WebView yüklendikten 1200ms sonra (AppState === 'active' iken) çalıştır
    setTimeout(() => {
      if (AppState.currentState === 'active' && !isPurchaseInProgressRef.current) {
        void initMetaSdkAndActivateApp();
      }
    }, 1200);

    // Canlı mağaza fiyatlarını (RevenueCat Offerings) ve A/B kampanya modunu web tarafına dinamik aktar
    // Not: Özel paket kimliklerinde (misil / misilaylik) RevenueCat packageType='CUSTOM' döndürebildiği için selectPackageForPlan hem packageType hem identifier + A/B varyant kontrolü yapar.
    (async () => {
      try {
        // 1. Cihazın kalıcı A/B kohort tohumunu (device_uid), kalıcı %50/%50 split kohortunu ve son bilinen aktif varyantını yükle
        const [[, storedSeed], [, storedSplitCohort], [, storedAbVar]] = await AsyncStorage.multiGet([
          '@mishil_ab_device_seed',
          '@mishil_split_cohort_variant',
          '@mishil_assigned_ab_variant',
        ]);
        let deviceSeed = storedSeed ? String(storedSeed).trim() : '';
        if (!deviceSeed) {
          deviceSeed = `mishil_${Platform.OS}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
          void AsyncStorage.setItem('@mishil_ab_device_seed', deviceSeed);
        }
        const stickySplitCohort: 'group_a' | 'group_b' =
          storedSplitCohort === 'group_a' || storedSplitCohort === 'group_b'
            ? storedSplitCohort
            : assignDeterministicAbVariant(deviceSeed);
        if (storedSplitCohort !== stickySplitCohort) {
          void AsyncStorage.setItem('@mishil_split_cohort_variant', stickySplitCohort);
        }
        let resolvedVariant: PreferredAbVariant =
          storedAbVar === 'group_a' || storedAbVar === 'group_b' ? storedAbVar : 'auto';

        // 2. Kurucu Kokpitindeki aktif kampanya modunu (/api/v1/analytics/ab-client-config) 2.2sn zaman aşımıyla sorgula
        try {
          const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
          const tId = ctrl ? setTimeout(() => ctrl.abort(), 2200) : null;
          const resp = await fetch(
            `${MISHIL_WEB_ORIGIN}/api/v1/analytics/ab-client-config?platform=${encodeURIComponent(Platform.OS)}&device_uid=${encodeURIComponent(deviceSeed)}`,
            ctrl ? { signal: ctrl.signal } : undefined
          );
          if (tId) clearTimeout(tId);
          if (resp && resp.ok) {
            const cfg = await resp.json();
            const serverMode = String(cfg?.active_mode || '').trim().toLowerCase();
            if (serverMode === 'ab_split_50_50') {
              // %50/%50 modunda cihazın kalıcı split kohortu (stickySplitCohort) asla değişmez
              resolvedVariant = stickySplitCohort;
              void AsyncStorage.setItem('@mishil_assigned_ab_variant', resolvedVariant);
            } else if (serverMode === 'group_a' || serverMode === 'group_b') {
              // %100 A veya %100 B modunda aktif varyant güncellenir ancak @mishil_split_cohort_variant korunur
              resolvedVariant = serverMode;
              void AsyncStorage.setItem('@mishil_assigned_ab_variant', resolvedVariant);
            }
          }
        } catch {}

        setPreferredAbVariant(resolvedVariant);

        const offerings = await getOfferings();
        const m = selectPackageForPlan(offerings, 'monthly', resolvedVariant);
        const a = selectPackageForPlan(offerings, 'yearly', resolvedVariant);
        const pricePayload = {
          monthly: m?.priceString || undefined,
          yearly: a?.priceString || undefined,
          monthlyPrice: m?.price,
          yearlyPrice: a?.price,
          currencyCode: m?.currencyCode || a?.currencyCode,
          introMonthly: m?.introPriceString || undefined,
          introMonthlyPrice: m?.introPrice,
          introEligibility: m?.introEligibility || 'unknown',
          introOfferType: m?.introOfferType || 'none',
          monthlyProductId: m?.productId || m?.rawPackage?.product?.identifier || undefined,
          offeringId: m?.offeringIdentifier || undefined,
          abVariant: resolvedVariant,
        };
        webviewRef.current?.injectJavaScript(`
          (function() {
            window.__MISHIL_STORE_PRICES__ = ${JSON.stringify(pricePayload)};
            if (typeof window.applyStorePrices === 'function') {
              window.applyStorePrices(window.__MISHIL_STORE_PRICES__);
            }
            true;
          })();
        `);
      } catch (e) {}
    })();

    // Bildirim ayarlarını ve 14 günlük bakım bildirimlerini yalnızca aktif VIP / Aile VIP abonesiyse OS kuyruğuna senkronize et
    (async () => {
      try {
        const [[, rawProfile], [, rawSubAct], [, rawSubPlan]] = await AsyncStorage.multiGet([
          '@mishil_baby_profile',
          '@mishil_subscription_active',
          '@mishil_subscription_plan',
        ]);
        let pObj: any = null;
        try { pObj = rawProfile ? JSON.parse(rawProfile) : null; } catch {}
        const notifSettings = await getStoredNotificationSettings();
        const isVipStored = rawSubAct === 'true' || rawSubPlan === 'family_vip';
        if (pObj?.babyName && isVipStored) {
          await syncCareNotifications(
            {
              babyName: pObj.babyName,
              babyBdate: pObj.babyBdate,
              lang: pObj.lang || appLangRef.current,
              vaccineCountry: pObj.vaccineCountry || notifSettings.vaccineCountry,
              isLiveSleepingToday: Boolean(pObj.isLiveSleepingToday),
              completedVaccineMonths: Array.isArray(pObj.completedVaccineMonths) ? pObj.completedVaccineMonths : undefined,
            },
            notifSettings
          );
        } else if (!isVipStored) {
          await cancelAllCareNotifications();
        }
        webviewRef.current?.injectJavaScript(`
          (function() {
            window.__MISHIL_NOTIFICATION_SETTINGS__ = ${JSON.stringify(notifSettings)};
            if (typeof window.applyNotificationSettings === 'function') {
              window.applyNotificationSettings(window.__MISHIL_NOTIFICATION_SETTINGS__);
            }
            true;
          })();
        `);
      } catch (e) {}
    })();
  }, [syncEntitlementToWebView, hydrateWebViewStorage, sendLockscreenStateSync, focusSleepViewInWebView]);

  // Ana çerçeve hatası (TLS, DNS, 5xx, timeout) → cold-start için sessiz retry,
  // denemeler tükenince gömülü çevrimdışı sürüme düş (boş ekran yerine)
  const handleLoadFailure = useCallback(() => {
    clearTimers();
    if (useOffline) return; // zaten çevrimdışı sürümdeyiz
    if (retryCountRef.current < MAX_AUTO_RETRY) {
      setStatus('error');
      retryCountRef.current += 1;
      const delay = 2500 * retryCountRef.current; // 2.5s, 5s, 7.5s — Railway uyanana kadar
      autoRetryTimer.current = setTimeout(() => {
        setStatus('loading');
        armWatchdog();
        webviewRef.current?.reload();
      }, delay);
      return;
    }
    // Otomatik denemeler bitti
    if (HAS_OFFLINE_HTML) {
      setUseOffline(true);
      setStatus('ready');
      startReconnectProbe();
    } else {
      setStatus('error'); // gömülü sürüm yoksa "Tekrar Dene" ekranında kal
    }
  }, [armWatchdog, useOffline, startReconnectProbe]);

  const onError = useCallback((e: any) => {
    // Alt kaynak (font/ses) hatalarını yok say; sadece ana doküman hatası önemli
    const ne = e?.nativeEvent;
    if (ne && ne.url && !String(ne.url).startsWith('https://mishil-production.up.railway.app')) return;
    handleLoadFailure();
  }, [handleLoadFailure]);

  const onHttpError = useCallback((e: any) => {
    const ne = e?.nativeEvent;
    // Yalnızca ana sayfa isteği 5xx/404 dönerse hata say
    if (ne && ne.url && ne.url !== MISHIL_WEB_URL) return;
    if (ne && ne.statusCode && ne.statusCode < 500 && ne.statusCode !== 404) return;
    handleLoadFailure();
  }, [handleLoadFailure]);

  // Android: WebView render süreci öldürüldü (düşük RAM'li cihazlarda OOM)
  // Bu yakalanmazsa uygulama komple çöker ("uygulama açılmıyor / kapanıyor")
  const onRenderProcessGone = useCallback((e: any) => {
    e?.preventDefault?.();
    setStatus('loading');
    armWatchdog();
    // ref üzerinden yeniden yükle; render süreci gittiği için reload() güvenli
    setTimeout(() => webviewRef.current?.reload(), 300);
    return true;
  }, [armWatchdog]);

  // iOS eşdeğeri
  const onContentProcessDidTerminate = useCallback(() => {
    setStatus('loading');
    armWatchdog();
    setTimeout(() => webviewRef.current?.reload(), 300);
  }, [armWatchdog]);

  const doRetry = useCallback(() => {
    clearTimers();
    stopReconnectProbe();
    retryCountRef.current = 0;
    isPurchaseInProgressRef.current = false;
    purchaseStartedAtRef.current = 0;
    setStatus('loading');
    armWatchdog();
    if (useOffline) {
      setUseOffline(false); // source {uri}'ye döner, kendisi yeniden yükler
    } else {
      webviewRef.current?.reload();
    }
  }, [armWatchdog, useOffline]);

  // Haptik yardımcı (Haptics 2.0)
  const triggerHaptic = async (level: string) => {
    try {
      if (level === 'heavy') await Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Heavy);
      else if (level === 'medium') await Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium);
      else if (level === 'success') await Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
      else if (level === 'selection') await Haptics.selectionAsync();
      else await Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    } catch {}
  };

  // Web tarafına güvenli toast gönder
  const webToast = useCallback((text: string) => {
    const safe = String(text).replace(/[`\\$]/g, '');
    webviewRef.current?.injectJavaScript(
      `(function(){ typeof showToast === 'function' && showToast('${safe}'); true; })();`
    );
  }, []);

  // Pro'yu YALNIZCA doğrulanmış satın alma/geri yükleme sonrası aç
  const grantProInWebView = useCallback((plan: string | null, text: string) => {
    const safe = String(text).replace(/[`\\$]/g, '');
    const planLine = plan
      ? `localStorage.setItem('mishil_subscription_plan', '${String(plan).replace(/[^a-z]/gi, '')}');`
      : '';
    // Native kalıcı depoya da yaz (Çift Katmanlı Koruma)
    void AsyncStorage.setItem('@mishil_onboarding_completed', 'true');
    void AsyncStorage.setItem('@mishil_subscription_active', 'true');
    void AsyncStorage.setItem('@mishil_has_ever_subscribed', '1');
    void AsyncStorage.removeItem('@mishil_trial_start');
    if (plan) void AsyncStorage.setItem('@mishil_subscription_plan', String(plan));
    void (async () => {
      try {
        const rawProfile = await AsyncStorage.getItem('@mishil_baby_profile');
        const pObj = rawProfile ? JSON.parse(rawProfile) : null;
        if (pObj?.babyName) {
          const notifSettings = await getStoredNotificationSettings();
          await syncCareNotifications(
            {
              babyName: pObj.babyName,
              babyBdate: pObj.babyBdate,
              lang: pObj.lang || appLangRef.current,
              vaccineCountry: pObj.vaccineCountry || notifSettings.vaccineCountry,
              isLiveSleepingToday: Boolean(pObj.isLiveSleepingToday),
              completedVaccineMonths: Array.isArray(pObj.completedVaccineMonths) ? pObj.completedVaccineMonths : undefined,
            },
            notifSettings
          );
        }
      } catch {}
    })();

    webviewRef.current?.injectJavaScript(`
      (function() {
        try {
          if (typeof window.clearStoreWatchdog === 'function') window.clearStoreWatchdog();
          else if (window.storeWatchdogTimer) { clearTimeout(window.storeWatchdogTimer); window.storeWatchdogTimer = null; }
          if (typeof resetPurchaseButtons === 'function') resetPurchaseButtons();
          if (typeof clearFreeSoundPreviewTimer === 'function') clearFreeSoundPreviewTimer({ skipAccrue: true, clearNativePreviewTimer: true });
          if (typeof commitOnboardingProfile === 'function') commitOnboardingProfile();
          localStorage.setItem('mishil_onboarding_completed', 'true');
          localStorage.setItem('mishil_subscription_active', 'true');
          localStorage.setItem('mishil_has_ever_subscribed', '1');
          localStorage.removeItem('mishil_trial_start');
          ${planLine}
          var screen = document.getElementById('screen-onboarding');
          if (screen) screen.classList.remove('active');
          var renewalModal = document.getElementById('vip-renewal-modal');
          if (renewalModal) renewalModal.classList.remove('active');
          if (typeof loadBabyProfile === 'function') loadBabyProfile();
          if (typeof updateSubscriptionStatusUI === 'function') updateSubscriptionStatusUI();
          if (typeof renderAllViews === 'function') renderAllViews();
          typeof showToast === 'function' && showToast('${safe}');
        } catch (e) {}
        true;
      })();
    `);
  }, []);

  // JS Bridge mesaj handler
  const onMessage = useCallback(async (event: WebViewMessageEvent) => {
    try {
      const msg = JSON.parse(event.nativeEvent.data);

      switch (msg.type) {
        case 'SET_LANGUAGE': {
          const nextLang = updateNativeLang(msg.lang || msg.payload?.lang);
          const rawProfile = await AsyncStorage.getItem('@mishil_baby_profile');
          let pObj: any = null;
          try { pObj = rawProfile ? JSON.parse(rawProfile) : null; } catch {}
          if (pObj) {
            pObj.lang = nextLang;
            void AsyncStorage.setItem('@mishil_baby_profile', JSON.stringify(pObj));
          }
          const notifSettings = await getStoredNotificationSettings();
          notifSettings.lang = nextLang;
          await saveStoredNotificationSettings({ lang: nextLang });
          const [[, rawSubActL], [, rawSubPlanL]] = await AsyncStorage.multiGet([
            '@mishil_subscription_active',
            '@mishil_subscription_plan',
          ]);
          if (rawSubActL === 'true' || rawSubPlanL === 'family_vip' || msg.isVipActive) {
            await syncCareNotifications(
              {
                babyName: pObj?.babyName,
                babyBdate: pObj?.babyBdate,
                lang: nextLang,
                vaccineCountry: pObj?.vaccineCountry || notifSettings.vaccineCountry,
                isLiveSleepingToday: Boolean(pObj?.isLiveSleepingToday),
                completedVaccineMonths: Array.isArray(pObj?.completedVaccineMonths) ? pObj.completedVaccineMonths : undefined,
              },
              notifSettings
            );
          } else {
            await cancelAllCareNotifications();
          }
          break;
        }

        case 'SYNC_CARE_NOTIFICATIONS':
        case 'SAVE_PROFILE':
          if (msg.payload) {
            const payloadLang = msg.payload.lang ? updateNativeLang(msg.payload.lang) : appLangRef.current;
            const profileToStore = { ...msg.payload, lang: payloadLang };
            void AsyncStorage.setItem('@mishil_baby_profile', JSON.stringify(profileToStore));
            if (msg.payload.subscriptionPlan === 'family_vip') {
              void AsyncStorage.setItem('@mishil_subscription_plan', 'family_vip');
            }
            if (msg.payload.vaccineCountry) {
              void saveStoredNotificationSettings({ vaccineCountry: msg.payload.vaccineCountry });
            }
            void AsyncStorage.multiGet(['@mishil_subscription_active', '@mishil_subscription_plan']).then(
              ([[, rAct], [, rPln]]) => {
                if (rAct === 'true' || rPln === 'family_vip' || msg.payload?.subscriptionPlan === 'family_vip' || msg.payload?.isVipActive) {
                  void syncCareNotifications({
                    babyName: msg.payload.babyName,
                    babyBdate: msg.payload.babyBdate,
                    lang: payloadLang,
                    vaccineCountry: msg.payload.vaccineCountry,
                    isLiveSleepingToday: Boolean(msg.payload.isLiveSleepingToday),
                    completedVaccineMonths: Array.isArray(msg.payload.completedVaccineMonths) ? msg.payload.completedVaccineMonths : undefined,
                  });
                } else {
                  void cancelAllCareNotifications();
                }
              }
            );
          }
          break;

        case 'UPDATE_NOTIFICATION_SETTINGS':
          if (msg.payload) {
            const nextLang = msg.payload.lang ? updateNativeLang(msg.payload.lang) : appLangRef.current;
            void saveStoredNotificationSettings({ ...msg.payload, lang: nextLang }).then(async (updatedSettings) => {
              const [[, rawProfile], [, rAct], [, rPln]] = await AsyncStorage.multiGet([
                '@mishil_baby_profile',
                '@mishil_subscription_active',
                '@mishil_subscription_plan',
              ]);
              let pObj: any = null;
              try { pObj = rawProfile ? JSON.parse(rawProfile) : null; } catch {}
              if (rAct === 'true' || rPln === 'family_vip' || msg.payload?.isVipActive) {
                await syncCareNotifications(
                  {
                    babyName: pObj?.babyName,
                    babyBdate: pObj?.babyBdate,
                    lang: nextLang,
                    vaccineCountry: msg.payload.vaccineCountry || pObj?.vaccineCountry || updatedSettings.vaccineCountry,
                    isLiveSleepingToday: Boolean(msg.payload.isLiveSleepingToday ?? pObj?.isLiveSleepingToday),
                    completedVaccineMonths: Array.isArray(msg.payload.completedVaccineMonths)
                      ? msg.payload.completedVaccineMonths
                      : (Array.isArray(pObj?.completedVaccineMonths) ? pObj.completedVaccineMonths : undefined),
                  },
                  updatedSettings
                );
                if (updatedSettings.sweetSpotAlertEnabled === false) {
                  await cancelSweetSpotNotification('disabled_in_settings');
                } else {
                  webviewRef.current?.injectJavaScript(`
                    (function() {
                      try {
                        if (typeof window.syncSweetSpotNotificationToNative === 'function') {
                          window.syncSweetSpotNotificationToNative({ force: true });
                        }
                      } catch (e) {}
                      true;
                    })();
                  `);
                }
              } else {
                await cancelAllCareNotifications();
                await cancelSweetSpotNotification('not_vip');
              }
              webToast(
                nextLang === 'de'
                  ? '✅ Benachrichtigungseinstellungen aktualisiert.'
                  : (nextLang === 'en' ? '✅ Notification preferences updated.' : '✅ Bildirim tercihleri güncellendi.')
              );
            });
          }
          break;

        case 'ONBOARDING_COMPLETED':
          void AsyncStorage.setItem('@mishil_onboarding_completed', 'true');
          void storage.mergeDeviceQuotas({ onboardedOnce: true });
          logMetaOnboardingCompleted();
          break;

        case 'TRIGGER_CAMPAIGN_NOTIFICATION':
          if (msg.payload && typeof msg.payload === 'object') {
            void triggerImmediateCampaignNotification({
              pulseId: String(msg.payload.pulseId || ''),
              title: String(msg.payload.title || 'Mışıl Baby'),
              body: String(msg.payload.body || ''),
              ctaAction: msg.payload.ctaAction ? String(msg.payload.ctaAction) : undefined,
            });
          }
          break;

        case 'CAMPAIGN_TAP_ACK':
          if (msg.payload && typeof msg.payload === 'object') {
            void markCampaignNotificationTapAcked(
              String(msg.payload.pulseId || ''),
              msg.payload.dedupKey ? String(msg.payload.dedupKey) : undefined
            );
          }
          break;

        case 'SYNC_DEVICE_QUOTAS':
          if (msg.payload && typeof msg.payload === 'object') {
            void storage.mergeDeviceQuotas(msg.payload);
          }
          break;

        case 'REQUEST_DEVICE_QUOTAS':
          void hydrateWebViewStorage();
          break;

        case 'CLEAR_PERSONAL_DATA':
          if (msg.payload && typeof msg.payload === 'object') {
            await storage.mergeDeviceQuotas(msg.payload);
          }
          await storage.clearPersonalAppData();
          await nativeAudio.stopSound(sendAudioState, 'user');
          await nativeLiveSleep.stopNativeLiveSleep();
          break;

        case 'HAPTIC':
          await triggerHaptic(msg.level || 'light');
          break;

        case 'AUDIO_PLAY':
          // { id, url, title?, subtitle?, isVip?, previewBudgetMs? } — url app.html tarafında mutlak hâle getirilir
          if (msg.id && msg.url) {
            await nativeAudio.playSound(String(msg.id), String(msg.url), sendAudioState, {
              title: msg.title ? String(msg.title) : undefined,
              subtitle: msg.subtitle ? String(msg.subtitle) : undefined,
              isVip: Boolean(msg.isVip),
              previewBudgetMs: typeof msg.previewBudgetMs === 'number' ? msg.previewBudgetMs : Number(msg.previewBudgetMs) || undefined,
            });
          }
          break;

        case 'AUDIO_STOP':
          await nativeAudio.stopSound(sendAudioState, 'user');
          break;

        case 'AUDIO_TIMER':
          nativeAudio.startTimer(Number(msg.minutes) || 0, sendAudioState, msg.fadeOut !== false);
          break;

        case 'AUDIO_VOLUME':
          await nativeAudio.setVolume(Number(msg.value), Boolean(msg.isFadeStep));
          break;

        case 'LIVE_SLEEP_START':
          if (msg.startEpochMs) {
            if (msg.mode !== 'nursing') {
              void cancelSweetSpotNotification('live_sleep_started');
            }
            await nativeLiveSleep.startNativeLiveSleep({
              startEpochMs: Number(msg.startEpochMs),
              sleepLabel: String(msg.sleepLabel || ''),
              subtitle: msg.subtitle ? String(msg.subtitle) : undefined,
              babyName: msg.babyName ? String(msg.babyName) : undefined,
              showBabyNameOnLockScreen: Boolean(msg.showBabyNameOnLockScreen),
              lang: (msg.lang === 'en' || msg.lang === 'de') ? msg.lang : 'tr',
              mode: msg.mode === 'nursing' ? 'nursing' : 'sleep',
              isPaused: Boolean(msg.isPaused),
              pausedElapsedSec: typeof msg.pausedElapsedSec === 'number' ? Number(msg.pausedElapsedSec) : undefined,
            });
          }
          break;

        case 'LIVE_SLEEP_UPDATE':
          if (msg.startEpochMs) {
            await nativeLiveSleep.updateNativeLiveSleep({
              startEpochMs: Number(msg.startEpochMs),
              sleepLabel: msg.sleepLabel ? String(msg.sleepLabel) : undefined,
              subtitle: msg.subtitle ? String(msg.subtitle) : undefined,
              babyName: msg.babyName ? String(msg.babyName) : undefined,
              showBabyNameOnLockScreen: typeof msg.showBabyNameOnLockScreen === 'boolean' ? msg.showBabyNameOnLockScreen : undefined,
              mode: msg.mode ? (msg.mode === 'nursing' ? 'nursing' : 'sleep') : undefined,
              isPaused: typeof msg.isPaused === 'boolean' ? msg.isPaused : undefined,
              pausedElapsedSec: typeof msg.pausedElapsedSec === 'number' ? Number(msg.pausedElapsedSec) : undefined,
            });
          }
          break;

        case 'LIVE_SLEEP_STOP':
          await nativeLiveSleep.stopNativeLiveSleep();
          break;

        case 'REQUEST_LOCKSCREEN_SYNC':
          await sendLockscreenStateSync();
          break;

        case 'PURCHASE_PACKAGE': {
          // Aktif satın alma akışı devam ederken (240sn self-healing kilit altında) gelen mükerrer tıklamaları native köprüde de kes
          if (isPurchaseLockActive()) {
            break;
          }
          isPurchaseInProgressRef.current = true;
          purchaseStartedAtRef.current = Date.now();
          const curLang = appLangRef.current;
          const isDe = curLang === 'de';
          const isEn = curLang === 'en';
          // Web tarafına satın almanın native tarafta başladığını bildir
          webviewRef.current?.injectJavaScript(`
            (function() {
              if (window.MishilNative && typeof window.MishilNative.onPurchaseStarted === 'function') {
                window.MishilNative.onPurchaseStarted();
              }
              true;
            })();
          `);

          try {
            const plan = msg.plan === 'yearly' ? 'yearly' : 'monthly';
            const offerings = await getCachedOrFetchOfferings();
            const pkg = selectPackageForPlan(offerings, plan, getPreferredAbVariant());

            let result = await purchasePackage(pkg?.identifier || plan, pkg?.rawPackage);

            // StoreKit Sandbox gecikmesi durumunda kısa bir retry sorgulaması (1.5 sn sonra)
            if (result.success && !result.isActive) {
              try {
                await new Promise(resolve => setTimeout(resolve, 1500));
                const Purchases = require('react-native-purchases').default;
                const info = await Purchases.getCustomerInfo();
                if (hasActiveEntitlement(info)) {
                  result = { success: true, isActive: true, customerInfo: info };
                }
              } catch (retryErr) {}
            }

            if (result.success && result.isActive) {
              // Yalnızca GERÇEKTEN aktif hak varsa VIP'yi aç
              grantProInWebView(
                plan,
                isDe ? '🎉 Mışıl VIP aktiviert!' : (isEn ? '🎉 Mışıl VIP activated!' : '🎉 Mışıl VIP aktif edildi!')
              );
              const cInfo = result.customerInfo;
              const activeEnts = cInfo?.entitlements?.active || {};
              const firstEntKey = Object.keys(activeEnts)[0];
              const firstEnt = activeEnts[PRO_ENTITLEMENT_ID] || activeEnts['mışıl_baby_pro'] || (firstEntKey ? activeEnts[firstEntKey] : null);
              const txObj = result.transaction;
              const resolvedProductId =
                firstEnt?.productIdentifier ||
                pkg?.identifier ||
                (Platform.OS === 'android'
                  ? (plan === 'yearly' ? 'misil' : 'misilaylik')
                  : (plan === 'yearly' ? 'misil_annual' : 'misil_monthly'));
              const resolvedTxId =
                txObj?.transactionIdentifier ||
                txObj?.purchaseToken ||
                (firstEnt?.originalPurchaseDate ? `${resolvedProductId}_${firstEnt.originalPurchaseDate}` : undefined);
              const fallbackDedupKey = `${cInfo?.originalAppUserId || 'anon'}_${resolvedProductId}_${firstEnt?.expirationDate || firstEnt?.originalPurchaseDate || 'once'}`;
              void logMetaSubscriptionPurchase({
                plan,
                price: pkg?.price,
                introPrice: pkg?.introPrice,
                introEligibility: pkg?.introEligibility,
                introOfferType: pkg?.introOfferType,
                periodType: firstEnt?.periodType,
                currencyCode: pkg?.currencyCode,
                productId: resolvedProductId,
                transactionId: resolvedTxId,
                fallbackDedupKey,
              });
              const metaIds = await getMetaAttributionIdentifiers().catch(() => ({} as { anonId?: string; advertiserId?: string }));
              const purchaseMeta = JSON.stringify({
                subscriberId: cInfo?.originalAppUserId || undefined,
                originalAppUserId: cInfo?.originalAppUserId || undefined,
                originalTransactionId: txObj?.transactionIdentifier || undefined,
                purchaseToken: txObj?.purchaseToken || txObj?.transactionIdentifier || undefined,
                plan,
                productId: resolvedProductId,
                introOfferType: pkg?.introOfferType || undefined,
                offeringId: pkg?.offeringIdentifier || undefined,
                platform: Platform.OS === 'android' ? 'android' : 'ios',
                store: firstEnt?.store || (Platform.OS === 'android' ? 'PLAY_STORE' : 'APP_STORE'),
                periodType: firstEnt?.periodType || 'NORMAL',
                willRenew: firstEnt ? firstEnt.willRenew !== false : true,
                originalPurchaseDate: firstEnt?.originalPurchaseDate || undefined,
                expirationDate: firstEnt?.expirationDate || undefined,
                metaAnonId: metaIds.anonId || undefined,
                metaAdvertiserId: metaIds.advertiserId || undefined,
                isActive: true,
              });
              webviewRef.current?.injectJavaScript(`
                (function() {
                  window.__MISHIL_SUB_META__ = ${purchaseMeta};
                  if (window.MishilNative && typeof window.MishilNative.onPurchaseSuccess === 'function') {
                    window.MishilNative.onPurchaseSuccess(${purchaseMeta});
                  }
                  true;
                })();
              `);
              isPurchaseInProgressRef.current = false;
              purchaseStartedAtRef.current = 0;
              void syncEntitlementToWebView();
            } else if (result.cancelled) {
              // Kullanıcı ödeme penceresini kapattı veya vazgeçti — sıfır sahte hata, butonu sessizce normale döndür
              webviewRef.current?.injectJavaScript(`
                (function() {
                  if (window.MishilNative && typeof window.MishilNative.onPurchaseCancelled === 'function') {
                    window.MishilNative.onPurchaseCancelled();
                  } else if (typeof resetPurchaseButtons === 'function') {
                    resetPurchaseButtons();
                  }
                  true;
                })();
              `);
            } else {
              console.warn('[Purchase] Satın alma tamamlanamadı:', result.error);
              const isIOS = Platform.OS === 'ios';
              const safeErrCode = String(result.error || 'purchase_failed').replace(/[^a-z0-9_]/gi, '').slice(0, 32);
              let errorMsg = isDe
                ? '⚠️ Kauf konnte nicht abgeschlossen werden. Bitte erneut versuchen.'
                : (isEn
                    ? '⚠️ Purchase could not be completed. Please try again.'
                    : '⚠️ Satın alma işlemi tamamlanamadı. Lütfen tekrar deneyiniz.');
              if (result.error === 'no_package') {
                errorMsg = isIOS
                  ? (isDe
                      ? '⚠️ Store-Paket wird vorbereitet, bitte in wenigen Sekunden erneut versuchen.'
                      : isEn
                        ? '⚠️ Store package is preparing, please try again in a few seconds.'
                        : '⚠️ Mağaza paketi hazırlanıyor, lütfen birkaç saniye sonra tekrar deneyiniz.')
                  : (isDe
                      ? '⚠️ Verbindung zu Google Play fehlgeschlagen. Bitte Google-Play-Konto und Internetverbindung prüfen.'
                      : isEn
                        ? '⚠️ Could not connect to Google Play. Please verify your Google Play account and internet connection.'
                        : '⚠️ Google Play mağazasına bağlanılamadı. Lütfen cihazınızda Google Play hesabınızın açık olduğunu ve internet bağlantınızı kontrol ediniz.');
              } else if (isIOS) {
                errorMsg = isDe
                  ? '⚠️ Apple StoreKit-Transaktion konnte nicht abgeschlossen werden. Bitte Internetverbindung und Apple-ID prüfen.'
                  : (isEn
                      ? '⚠️ Apple StoreKit transaction could not be completed. Please check your internet connection and Apple ID.'
                      : '⚠️ Apple StoreKit işlemi tamamlanamadı. Lütfen internet bağlantınızı ve Apple Kimliğinizi kontrol edip tekrar deneyiniz.');
              } else {
                errorMsg = isDe
                  ? '⚠️ Google-Play-Zahlung konnte nicht abgeschlossen werden. Bitte Google-Play-Konto prüfen und erneut versuchen.'
                  : (isEn
                      ? '⚠️ Google Play billing could not be completed. Please check your Google Play Store account and try again.'
                      : '⚠️ Google Play ödeme işlemi tamamlanamadı. Lütfen Google Play Store uygulamasından hesabınızı kontrol edip tekrar deneyiniz.');
              }

              webviewRef.current?.injectJavaScript(`
                (function() {
                  if (window.MishilNative && typeof window.MishilNative.onPurchaseError === 'function') {
                    window.MishilNative.onPurchaseError('${errorMsg}', '${safeErrCode}');
                  } else {
                    if (typeof resetPurchaseButtons === 'function') resetPurchaseButtons();
                    if (typeof showToast === 'function') showToast('${errorMsg}');
                  }
                  true;
                })();
              `);
            }
          } finally {
            // İşlem bittiğinde kilidi kaldır, AppState artık güvenle çalışabilir
            isPurchaseInProgressRef.current = false;
            purchaseStartedAtRef.current = 0;
          }
          break;
        }

        case 'RESTORE_PURCHASES': {
          if (isPurchaseLockActive()) {
            break;
          }
          isPurchaseInProgressRef.current = true;
          purchaseStartedAtRef.current = Date.now();
          const curLang = appLangRef.current;
          const isDe = curLang === 'de';
          const isEn = curLang === 'en';
          let restoreGranted = false;
          try {
            const result = await restorePurchases();
            if (result.success && result.isActive) {
              restoreGranted = true;
              let detectedPlan: 'yearly' | 'monthly' = 'monthly';
              try {
                const Purchases = require('react-native-purchases').default;
                const customerInfo = await Purchases.getCustomerInfo();
                detectedPlan = getPlanFromCustomerInfo(customerInfo);
              } catch {}
              grantProInWebView(
                detectedPlan,
                isDe
                  ? '✅ Käufe wiederhergestellt (Mışıl Baby Pro Aktiv)'
                  : (isEn ? '✅ Purchases restored (Mışıl Baby Pro Active)' : '✅ Satın alımlar geri yüklendi (Mışıl Baby Pro Aktif)')
              );
            } else {
              webToast(
                isDe
                  ? 'ℹ️ Kein aktives Abonnement auf diesem Konto gefunden.'
                  : (isEn ? 'ℹ️ No active subscription found on this account to restore.' : 'ℹ️ Bu hesapta geri yüklenecek aktif bir abonelik bulunamadı.')
              );
            }
          } finally {
            isPurchaseInProgressRef.current = false;
            purchaseStartedAtRef.current = 0;
            if (!restoreGranted) {
              webviewRef.current?.injectJavaScript(`
                (function() {
                  if (typeof resetPurchaseButtons === 'function') resetPurchaseButtons();
                  true;
                })();
              `);
            }
          }
          break;
        }

        case 'MANAGE_SUBSCRIPTIONS': {
          const url = Platform.OS === 'ios'
            ? 'https://apps.apple.com/account/subscriptions'
            : 'https://play.google.com/store/account/subscriptions';
          await Linking.openURL(url).catch(err => console.warn('Abonelik yönetimi açılamadı:', err));
          break;
        }

        case 'OPEN_URL': {
          if (msg.url) {
            await Linking.openURL(String(msg.url)).catch(err => console.warn('Bağlantı açılamadı:', err));
          }
          break;
        }

        case 'REQUEST_NATIVE_REVIEW': {
          // Satın alma penceresi açıkken asla araya girme (Apple 3.1.2 & UX koruması)
          if (isPurchaseInProgressRef.current) {
            webviewRef.current?.injectJavaScript(`
              (function(){
                window.dispatchEvent(new MessageEvent('message', {
                  data: JSON.stringify({ type: 'NATIVE_REVIEW_RESULT', triggered: false, reason: 'purchase_in_flight', timestamp: 0 })
                }));
                true;
              })();
            `);
            break;
          }
          const reviewRes = await triggerNativeStoreReview();
          const safeReason = String(reviewRes.reason || 'error').replace(/[^a-z_]/gi, '');
          const safeTs = typeof reviewRes.timestamp === 'number' && Number.isFinite(reviewRes.timestamp)
            ? reviewRes.timestamp
            : 0;
          webviewRef.current?.injectJavaScript(`
            (function(){
              window.dispatchEvent(new MessageEvent('message', {
                data: JSON.stringify({
                  type: 'NATIVE_REVIEW_RESULT',
                  triggered: ${reviewRes.triggered ? 'true' : 'false'},
                  reason: '${safeReason}',
                  timestamp: ${safeTs}
                })
              }));
              true;
            })();
          `);
          break;
        }

        case 'SYNC_SWEETSPOT_NOTIFICATION': {
          const [rAct, rPln, notifSettings] = await Promise.all([
            AsyncStorage.getItem('@mishil_subscription_active'),
            AsyncStorage.getItem('@mishil_subscription_plan'),
            getStoredNotificationSettings(),
          ]);
          const payload = msg.payload && typeof msg.payload === 'object' ? msg.payload : {};
          const isVip = rAct === 'true' || rPln === 'family_vip';
          await syncSweetSpotNotification({
            ...payload,
            isVipActive: isVip,
            sweetSpotAlertEnabled:
              notifSettings.sweetSpotAlertEnabled !== false && payload.sweetSpotAlertEnabled !== false,
            routineSleepEnabled: notifSettings.routineSleepEnabled,
            routineTime: notifSettings.routineTime,
            lang: payload.lang || notifSettings.lang || appLangRef.current,
          });
          break;
        }

        case 'LOCAL_NOTIF_SYNC_GROUP': {
          const [rAct, rPln] = await Promise.all([
            AsyncStorage.getItem('@mishil_subscription_active'),
            AsyncStorage.getItem('@mishil_subscription_plan'),
          ]);
          const isVip = rAct === 'true' || rPln === 'family_vip';
          const rawPayload =
            msg.payload && typeof msg.payload === 'object' && !Array.isArray(msg.payload)
              ? { ...msg.payload }
              : {};
          rawPayload.isVipActive = isVip;
          const res = await syncUniversalNotificationGroup(rawPayload);
          sendUniversalNotifResult(msg.requestId, res);
          break;
        }

        case 'LOCAL_NOTIF_CANCEL_GROUP': {
          const groupTag =
            typeof msg.groupTag === 'string'
              ? msg.groupTag
              : (msg.payload && typeof msg.payload.groupTag === 'string' ? msg.payload.groupTag : '');
          const res = await cancelUniversalNotificationGroup(groupTag);
          sendUniversalNotifResult(msg.requestId, res);
          break;
        }

        default:
          break;
      }
    } catch (e) {
      // Sessizce geç
    }
  }, [webToast, grantProInWebView, sendAudioState, updateNativeLang, sendLockscreenStateSync, hydrateWebViewStorage]);

  const autoRetrying = status === 'error' && retryCountRef.current > 0 && retryCountRef.current <= MAX_AUTO_RETRY;
  const isDeUI = appLang === 'de';
  const isEnUI = appLang === 'en';

  // Hata durumunda gösterilecek ekran — GERÇEK yeniden deneme butonu ile
  const renderError = () => (
    <View style={styles.errorContainer}>
      <Text style={styles.errorIcon}>🌙</Text>
      <Text style={styles.errorTitle}>
        {isDeUI ? 'Verbindung fehlgeschlagen' : (isEnUI ? 'Connection Failed' : 'Bağlantı Kurulamadı')}
      </Text>
      <Text style={styles.errorSub}>
        {isDeUI ? 'Bitte Internetverbindung prüfen.' : (isEnUI ? 'Please check your internet connection.' : 'İnternet bağlantınızı kontrol edin.')}{'\n'}
        {autoRetrying
          ? (isDeUI ? 'Erneute Verbindung zum Server...' : (isEnUI ? 'Reconnecting to server...' : 'Sunucuya yeniden bağlanılıyor...'))
          : (isDeUI ? 'Du kannst es unten erneut versuchen.' : (isEnUI ? 'You can try again using the button below.' : 'Aşağıdaki butonla tekrar deneyebilirsiniz.'))}
      </Text>
      {autoRetrying ? (
        <ActivityIndicator size="small" color="#E8A855" style={{ marginTop: 20 }} />
      ) : (
        <Pressable style={styles.retryBtn} onPress={doRetry} accessibilityRole="button">
          <Text style={styles.retryBtnText}>{isDeUI ? 'Erneut versuchen' : (isEnUI ? 'Try Again' : 'Tekrar Dene')}</Text>
        </Pressable>
      )}
    </View>
  );

  return (
    <View style={styles.container}>
      <StatusBar barStyle="light-content" backgroundColor="#0B0E17" />

      <WebView
        ref={webviewRef}
        source={
          useOffline
            ? { html: OFFLINE_HTML, baseUrl: MISHIL_WEB_ORIGIN }
            : { uri: MISHIL_WEB_URL }
        }
        style={styles.webview}
        injectedJavaScriptBeforeContentLoaded={INJECT_APP_META}
        onLoadStart={onLoadStart}
        onLoad={onLoad}
        onError={onError}
        onHttpError={onHttpError}
        onRenderProcessGone={onRenderProcessGone}
        onContentProcessDidTerminate={onContentProcessDidTerminate}
        onMessage={onMessage}

        // Ses ve medya
        allowsInlineMediaPlayback
        mediaPlaybackRequiresUserAction={false}
        allowsAirPlayForMediaPlayback={false}

        // Mikrofon ve kamera izinleri — Android WebView PermissionsRequest
        // @ts-ignore — react-native-webview prop, bazı TS versiyonlarında tip tanımsız olabilir
        onPermissionRequest={(req: any) => req.grant(req.resources)}
        allowsProtectedMedia

        // Performans ve görünüm
        renderLoading={() => (
          <View style={styles.loadingContainer}>
            <ActivityIndicator size="large" color="#E8A855" />
            <Text style={styles.loadingText}>
              {isDeUI ? 'Mışıl Baby wird geladen...' : (isEnUI ? 'Loading Mışıl Baby...' : 'Mışıl Baby Yükleniyor...')}
            </Text>
          </View>
        )}
        startInLoadingState={true}
        javaScriptEnabled
        domStorageEnabled
        thirdPartyCookiesEnabled
        sharedCookiesEnabled
        cacheEnabled={true}
        cacheMode="LOAD_NO_CACHE"
        mixedContentMode="never"

        // Harici pencere açan bağlantılar boş popup'ta takılmasın
        setSupportMultipleWindows={false}

        // Android render katmanı: donanım katmanı modern cihazlarda (özellikle Samsung)
        // çok daha akıcı. Yazılım katmanı yalnızca Android <9 (eski WebView boş ekran
        // bug'ı) için — 9+ donanım.
        androidLayerType={Number(Platform.Version) < 28 ? 'software' : 'hardware'}

        // URL değişikliklerinde izin ver
        onShouldStartLoadWithRequest={() => true}
      />

      {useOffline && (
        <Pressable style={styles.offlineBanner} onPress={doRetry} accessibilityRole="button">
          <Text style={styles.offlineBannerText}>
            {isDeUI
              ? '📴 Offline-Modus • Verbindung wird aufgebaut — tippen zum Wiederholen'
              : isEnUI
                ? '📴 Offline mode • reconnecting — tap to retry'
                : '📴 Çevrimdışı sürüm • yeniden bağlanılıyor — dokunup tekrar dene'}
          </Text>
        </Pressable>
      )}

      {status === 'error' && renderError()}
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0B0E17',
    paddingTop: Platform.OS === 'android' ? StatusBar.currentHeight : 0,
  },
  webview: {
    flex: 1,
    backgroundColor: '#0B0E17',
  },
  offlineBanner: {
    position: 'absolute',
    top: Platform.OS === 'android' ? (StatusBar.currentHeight || 0) : 0,
    left: 0,
    right: 0,
    backgroundColor: 'rgba(232,168,85,0.95)',
    paddingVertical: 6,
    paddingHorizontal: 12,
    alignItems: 'center',
  },
  offlineBannerText: {
    color: '#0B0F19',
    fontSize: 12,
    fontWeight: '600',
  },
  loadingContainer: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    flex: 1,
    backgroundColor: '#0B0E17',
    justifyContent: 'center',
    alignItems: 'center',
  },
  loadingText: {
    marginTop: 16,
    color: '#C9CEDC',
    fontSize: 13,
    letterSpacing: 0.5,
    fontWeight: '500',
    fontFamily: 'Inter',
  },
  errorContainer: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    flex: 1,
    backgroundColor: '#0B0E17',
    justifyContent: 'center',
    alignItems: 'center',
    padding: 32,
  },
  errorIcon: {
    fontSize: 48,
    marginBottom: 16,
  },
  errorTitle: {
    color: '#FFFFFF',
    fontSize: 18,
    fontWeight: '700',
    marginBottom: 8,
    textAlign: 'center',
  },
  errorSub: {
    color: '#8E99B0',
    fontSize: 13,
    textAlign: 'center',
    lineHeight: 20,
  },
  retryBtn: {
    marginTop: 24,
    paddingVertical: 14,
    paddingHorizontal: 36,
    borderRadius: 14,
    backgroundColor: '#E8A855',
  },
  retryBtnText: {
    color: '#0B0F19',
    fontSize: 15,
    fontWeight: '700',
  },
});
