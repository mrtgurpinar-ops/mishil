import { Platform } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import type { IntroEligibilityState, IntroOfferType } from '../subscription/revenuecat';

export const META_APP_ID = '1093539003520092';
export const META_LOGGED_TX_STORAGE_KEY = '@mishil_meta_logged_tx_ids_v1';
const MAX_STORED_TX_IDS = 50;

export interface MetaPurchaseLogInput {
  plan: 'monthly' | 'yearly';
  price?: number;
  introPrice?: number;
  introEligibility?: IntroEligibilityState;
  introOfferType?: IntroOfferType;
  periodType?: string;
  currencyCode?: string;
  isIntroOffer?: boolean;
  productId?: string;
  transactionId?: string;
  fallbackDedupKey?: string;
}

export interface MetaPurchaseLogResult {
  logged: boolean;
  reason?: string;
  amount?: number;
  currency?: string;
  transactionId?: string;
  isIntroOffer?: boolean;
  isFreeTrial?: boolean;
}

let isMetaInitialized = false;
let cachedTrackingGranted = false;
let activeInitPromise: Promise<{ initialized: boolean; trackingGranted: boolean }> | null = null;
let lastActivateAppLoggedAt = 0;
const ACTIVATE_APP_MIN_INTERVAL_MS = 15_000;
const inMemoryLoggedTxIds = new Set<string>();
const inFlightTxIds = new Set<string>();

function getFbSdkModules(): { Settings: any; AppEventsLogger: any; AppLink?: any; AEMReporterIOS?: any } | null {
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const fbsdk = require('react-native-fbsdk-next');
    if (!fbsdk || !fbsdk.Settings || !fbsdk.AppEventsLogger) {
      return null;
    }
    return {
      Settings: fbsdk.Settings,
      AppEventsLogger: fbsdk.AppEventsLogger,
      AppLink: fbsdk.AppLink,
      AEMReporterIOS: fbsdk.AEMReporterIOS,
    };
  } catch {
    return null;
  }
}

function getTrackingTransparencyModule(): {
  getTrackingPermissionsAsync?: () => Promise<{ status?: string; granted?: boolean }>;
  requestTrackingPermissionsAsync?: () => Promise<{ status?: string; granted?: boolean }>;
} | null {
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    return require('expo-tracking-transparency');
  } catch {
    return null;
  }
}

export function normalizeSubscriptionOrderId(rawId?: string): string {
  const trimmed = typeof rawId === 'string' ? rawId.trim() : '';
  if (!trimmed) return '';
  const withoutGpaSuffix = trimmed.startsWith('GPA.') ? trimmed.split('..')[0] : trimmed;
  return withoutGpaSuffix.slice(0, 128);
}

async function hasTransactionBeenLoggedInStorage(txId: string): Promise<boolean> {
  if (!txId) return false;
  if (inMemoryLoggedTxIds.has(txId)) return true;
  try {
    const raw = await AsyncStorage.getItem(META_LOGGED_TX_STORAGE_KEY);
    if (!raw) return false;
    const list = JSON.parse(raw);
    if (Array.isArray(list) && list.includes(txId)) {
      inMemoryLoggedTxIds.add(txId);
      return true;
    }
  } catch {}
  return false;
}

async function persistLoggedTransaction(txId: string): Promise<void> {
  if (!txId) return;
  inMemoryLoggedTxIds.add(txId);
  try {
    const raw = await AsyncStorage.getItem(META_LOGGED_TX_STORAGE_KEY);
    const list: string[] = raw ? JSON.parse(raw) : [];
    const safeList = Array.isArray(list) ? list.filter((x) => typeof x === 'string') : [];
    if (!safeList.includes(txId)) {
      safeList.push(txId);
    }
    const trimmed = safeList.slice(-MAX_STORED_TX_IDS);
    await AsyncStorage.setItem(META_LOGGED_TX_STORAGE_KEY, JSON.stringify(trimmed));
  } catch {}
}

/**
 * Apple Guideline 5.1.2(i) uyumlu Meta SDK & SKAdNetwork başlatıcısı:
 * - Derleme zamanında `isAutoInitEnabled: false`, `autoLogAppEventsEnabled: false`, `advertiserIDCollectionEnabled: false`
 *   olduğu için ATT izni çözümlenmeden native SDK hiçbir ağ isteği başlatmaz.
 * - Eşzamanlı çağrılar aynı `activeInitPromise` sözünü paylaşır ve tamamlandığında `cachedTrackingGranted` döner.
 */
export async function initMetaSdkAndActivateApp(): Promise<{ initialized: boolean; trackingGranted: boolean }> {
  if (isMetaInitialized) {
    // SDK zaten başlatıldıysa (ör. Android RootLayout soğuk başlangıç veya arka plandan ön plana dönüş),
    // en az 15sn aralıkla fb_mobile_activate_app sinyalini tekrar gönder ve flush et.
    const now = Date.now();
    if (now - lastActivateAppLoggedAt >= ACTIVATE_APP_MIN_INTERVAL_MS) {
      try {
        const fb = getFbSdkModules();
        if (fb) {
          fb.AppEventsLogger.logEvent('fb_mobile_activate_app', {
            platform: Platform.OS,
          });
          if (typeof fb.AppEventsLogger.flush === 'function') {
            fb.AppEventsLogger.flush();
          }
          lastActivateAppLoggedAt = now;
        }
      } catch {}
    }
    return { initialized: true, trackingGranted: cachedTrackingGranted };
  }
  if (activeInitPromise) {
    return activeInitPromise;
  }

  activeInitPromise = (async () => {
    try {
      const fb = getFbSdkModules();
      if (!fb) {
        return { initialized: false, trackingGranted: false };
      }

      let trackingGranted = Platform.OS !== 'ios';

      if (Platform.OS === 'ios') {
        const att = getTrackingTransparencyModule();
        if (att && typeof att.requestTrackingPermissionsAsync === 'function') {
          try {
            const perm = await att.requestTrackingPermissionsAsync();
            trackingGranted = Boolean(perm?.granted || perm?.status === 'granted');
          } catch {
            trackingGranted = false;
          }
        } else {
          trackingGranted = false;
        }

        try {
          if (typeof fb.Settings.setAdvertiserTrackingEnabled === 'function') {
            await fb.Settings.setAdvertiserTrackingEnabled(trackingGranted);
          }
        } catch {}
      }

      let sdkInitSucceeded = true;
      try {
        if (typeof fb.Settings.setAdvertiserIDCollectionEnabled === 'function') {
          fb.Settings.setAdvertiserIDCollectionEnabled(trackingGranted);
        }
        if (typeof fb.Settings.setAutoLogAppEventsEnabled === 'function') {
          fb.Settings.setAutoLogAppEventsEnabled(true);
        }
        if (typeof fb.Settings.initializeSDK === 'function') {
          await Promise.resolve(fb.Settings.initializeSDK());
        }
      } catch {
        sdkInitSucceeded = false;
      }
      if (!sdkInitSucceeded) {
        return { initialized: false, trackingGranted };
      }

      // YALNIZCA Android: Ertelenmiş derin bağlantı (Deferred App Link / Meta Ad Click) yakalayıcısı.
      // iOS'taki çalışan ve Apple tarafından onaylanmış ATT/SKAdNetwork akışına hiç dokunmamak ve
      // fb_mobile_activate_app olayını ağ çağrısıyla bekletmemek için fire-and-forget olarak yalnız Android'de tetiklenir.
      if (Platform.OS === 'android' && fb.AppLink && typeof fb.AppLink.fetchDeferredAppLink === 'function') {
        try {
          Promise.resolve(fb.AppLink.fetchDeferredAppLink()).catch(() => {});
        } catch {}
      }

      try {
        fb.AppEventsLogger.logEvent('fb_mobile_activate_app', {
          platform: Platform.OS,
        });
        if (typeof fb.AppEventsLogger.flush === 'function') {
          fb.AppEventsLogger.flush();
        }
        lastActivateAppLoggedAt = Date.now();
      } catch {}

      cachedTrackingGranted = trackingGranted;
      isMetaInitialized = true;
      return { initialized: true, trackingGranted };
    } catch {
      return { initialized: false, trackingGranted: false };
    } finally {
      activeInitPromise = null;
    }
  })();

  return activeInitPromise;
}

/**
 * Ebeveyn onboarding anketini tamamladığında Meta standart kayıt tamamlama olayını ateşler.
 */
export function logMetaOnboardingCompleted(): boolean {
  try {
    const fb = getFbSdkModules();
    if (!fb) return false;
    fb.AppEventsLogger.logEvent('fb_mobile_complete_registration', {
      fb_registration_method: 'onboarding_quiz',
    });
    return true;
  } catch {
    return false;
  }
}

/**
 * Kullanıcının ödediği gerçek abonelik tutarını (örn. İlk Ay 49.99 TRY, Standart Aylık 149.99 TRY, Yıllık 599.99 TRY)
 * çözer. iOS'ta yeni kullanıcılarda StoreKit `introEligibility === 'unknown'` döndüğünde ve `introPrice > 0`
 * tanımlı olduğunda (ve `periodType` açıkça `NORMAL` değilse veya `isIntroOffer` belirtilmişse) 49.99 indirimli fiyatı baz alır.
 */
export function resolveTransactedSubscriptionPrice(input: MetaPurchaseLogInput): {
  amount: number;
  isIntroOffer: boolean;
  isFreeTrial: boolean;
} {
  const plan = input.plan === 'yearly' ? 'yearly' : 'monthly';
  const periodUpper = String(input.periodType || '').trim().toUpperCase();
  const hasExplicitZeroIntro =
    typeof input.introPrice === 'number' && Number.isFinite(input.introPrice) && input.introPrice === 0;
  const isFreeTrialByType =
    plan === 'monthly' &&
    input.introEligibility !== 'ineligible' &&
    (periodUpper === 'TRIAL' ||
      input.introOfferType === 'free_trial' ||
      (hasExplicitZeroIntro &&
        (input.introEligibility === 'eligible' || (input.introEligibility === 'unknown' && periodUpper !== 'NORMAL'))));

  if (isFreeTrialByType) {
    return {
      amount: 0,
      isIntroOffer: true,
      isFreeTrial: true,
    };
  }

  const hasValidIntroPrice =
    typeof input.introPrice === 'number' && Number.isFinite(input.introPrice) && input.introPrice > 0;

  let isIntro = Boolean(input.isIntroOffer);
  if (!isIntro && plan === 'monthly') {
    if (periodUpper === 'INTRO' || periodUpper === 'INTRODUCTORY') {
      isIntro = true;
    } else if (
      hasValidIntroPrice &&
      input.introEligibility !== 'ineligible' &&
      (input.introEligibility === 'eligible' || (input.introEligibility === 'unknown' && periodUpper !== 'NORMAL'))
    ) {
      isIntro = true;
    }
  }

  let candidatePrice: number | undefined;
  if (isIntro && hasValidIntroPrice) {
    candidatePrice = input.introPrice;
  } else if (typeof input.price === 'number' && Number.isFinite(input.price) && input.price > 0) {
    candidatePrice = input.price;
  }

  const finalAmount =
    typeof candidatePrice === 'number' && candidatePrice > 0
      ? Number(candidatePrice.toFixed(2))
      : plan === 'yearly'
        ? 599.99
        : isIntro
          ? 49.99
          : 149.99;

  return {
    amount: finalAmount,
    isIntroOffer: isIntro,
    isFreeTrial: false,
  };
}

/**
 * Gerçek tahsil edilen abonelik tutarını ve işlem kimliğini (transactionId) senkron in-flight kilidi +
 * AsyncStorage kalıcılığıyla tekilleştirerek Meta'ya bildirir.
 * - Hem `Subscribe` hem de `logPurchase` olayları gerçek tahsilat tutarı (`rawPrice`), `fb_order_id` ve `_eventId`
 *   ile gönderilir; iOS cihazlarda ayrıca `AEMReporterIOS.logAEMEvent` tetiklenir.
 * - NOT: `restorePurchases` akışında ASLA çağrılmamalıdır.
 */
export async function logMetaSubscriptionPurchase(
  input: MetaPurchaseLogInput
): Promise<MetaPurchaseLogResult> {
  const fb = getFbSdkModules();
  if (!fb) {
    return { logged: false, reason: 'sdk_unavailable' };
  }

  const plan = input.plan === 'yearly' ? 'yearly' : 'monthly';
  const productId = (input.productId || (plan === 'yearly' ? 'misil_annual' : 'misil_monthly')).trim();
  const rawTxId = normalizeSubscriptionOrderId(input.transactionId);
  const fallbackKey = normalizeSubscriptionOrderId(input.fallbackDedupKey);
  const dedupKey = rawTxId || fallbackKey || `${productId}_${plan}_session_once`;

  // Senkron yarış kilidi: Eşzamanlı iki çağrı aynı dedupKey ile gelirse ikincisi await öncesinde anında elenir
  if (inMemoryLoggedTxIds.has(dedupKey) || inFlightTxIds.has(dedupKey)) {
    return { logged: false, reason: 'duplicate_transaction', transactionId: dedupKey };
  }
  inFlightTxIds.add(dedupKey);

  try {
    if (await hasTransactionBeenLoggedInStorage(dedupKey)) {
      return { logged: false, reason: 'duplicate_transaction', transactionId: dedupKey };
    }

    const { amount: rawPrice, isIntroOffer, isFreeTrial } = resolveTransactedSubscriptionPrice(input);
    const currency =
      typeof input.currencyCode === 'string' && input.currencyCode.trim().length === 3
        ? input.currencyCode.trim().toUpperCase()
        : 'TRY';

    const baseEventParams: Record<string, string | number> = {
      fb_currency: currency,
      fb_content_id: productId,
      fb_content_type: 'subscription',
      subscription_plan: plan,
      is_intro_offer: isIntroOffer ? 1 : 0,
      is_free_trial: isFreeTrial ? 1 : 0,
      fb_order_id: dedupKey,
    };
    const startTrialParams: Record<string, string | number> = {
      ...baseEventParams,
      _eventId: `${dedupKey}_StartTrial`,
      event_id: `${dedupKey}_StartTrial`,
    };
    const subscribeParams: Record<string, string | number> = {
      ...baseEventParams,
      _eventId: `${dedupKey}_Subscribe`,
      event_id: `${dedupKey}_Subscribe`,
    };
    const purchaseParams: Record<string, string | number> = {
      ...baseEventParams,
      _eventId: `${dedupKey}_Purchase`,
      event_id: `${dedupKey}_Purchase`,
    };

    if (isFreeTrial) {
      // Grup B (İlk Ay ₺0 Ücretsiz Deneme):
      // 1. Sahte ROAS/ciro şişmesini önlemek için logPurchase ÇAĞRILMAZ (0 TL purchase gönderilmez).
      // 2. Meta Reklam Yöneticisi ve iOS SKAdNetwork / AEM tarafından hem Deneme Başlatma
      //    hem de gerçek Abonelik dönüşümü olarak sayılması için StartTrial + Subscribe birlikte ateşlenir.
      fb.AppEventsLogger.logEvent('StartTrial', startTrialParams);
      fb.AppEventsLogger.logEvent('Subscribe', subscribeParams);
      if (Platform.OS === 'ios' && fb.AEMReporterIOS && typeof fb.AEMReporterIOS.logAEMEvent === 'function') {
        try {
          fb.AEMReporterIOS.logAEMEvent('StartTrial', 0, currency, startTrialParams);
          fb.AEMReporterIOS.logAEMEvent('Subscribe', 0, currency, subscribeParams);
        } catch {}
      }
    } else {
      // 1. Standart Meta `Subscribe` olayı (abonelik optimizasyonlu kampanyalarda SKAdNetwork / AEM değer
      //    filtresine takılmaması için rawPrice valueToSum ile gönderilir)
      fb.AppEventsLogger.logEvent('Subscribe', rawPrice, subscribeParams);

      // 2. Standart Meta `Purchase` olayı (gelir / ROAS kaynağı)
      fb.AppEventsLogger.logPurchase(rawPrice, currency, purchaseParams);

      if (Platform.OS === 'ios' && fb.AEMReporterIOS && typeof fb.AEMReporterIOS.logAEMEvent === 'function') {
        try {
          fb.AEMReporterIOS.logAEMEvent('Subscribe', rawPrice, currency, subscribeParams);
          fb.AEMReporterIOS.logAEMEvent('fb_mobile_purchase', rawPrice, currency, purchaseParams);
        } catch {}
      }
    }

    // Olaylar hatasız ateşlendikten sonra bellekte ve kalıcı depoda tekilleştir
    inMemoryLoggedTxIds.add(dedupKey);
    await persistLoggedTransaction(dedupKey);

    if (typeof fb.AppEventsLogger.flush === 'function') {
      fb.AppEventsLogger.flush();
    }

    return {
      logged: true,
      amount: rawPrice,
      currency,
      transactionId: dedupKey,
      isIntroOffer,
      isFreeTrial,
    };
  } catch {
    inMemoryLoggedTxIds.delete(dedupKey);
    return { logged: false, reason: 'exception' };
  } finally {
    inFlightTxIds.delete(dedupKey);
  }
}

export async function getMetaAttributionIdentifiers(): Promise<{
  anonId?: string;
  advertiserId?: string;
}> {
  const fb = getFbSdkModules();
  if (!fb || !fb.AppEventsLogger) {
    return {};
  }
  let anonId: string | undefined;
  let advertiserId: string | undefined;
  try {
    if (typeof fb.AppEventsLogger.getAnonymousID === 'function') {
      const rawAnon = await Promise.resolve(fb.AppEventsLogger.getAnonymousID());
      if (typeof rawAnon === 'string' && rawAnon.trim()) {
        anonId = rawAnon.trim();
      }
    }
  } catch {}
  try {
    if (typeof fb.AppEventsLogger.getAdvertiserID === 'function') {
      const rawAdv = await Promise.resolve(fb.AppEventsLogger.getAdvertiserID());
      if (typeof rawAdv === 'string' && rawAdv.trim() && !rawAdv.trim().startsWith('00000000')) {
        advertiserId = rawAdv.trim();
      }
    }
  } catch {}
  return { anonId, advertiserId };
}

export function __resetMetaAppEventsForTests(): void {
  isMetaInitialized = false;
  cachedTrackingGranted = false;
  activeInitPromise = null;
  lastActivateAppLoggedAt = 0;
  inMemoryLoggedTxIds.clear();
  inFlightTxIds.clear();
}
