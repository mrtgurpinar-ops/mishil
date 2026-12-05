import * as Notifications from 'expo-notifications';
import { Platform } from 'react-native';
import { CareLang, GENERIC_BABY_NAMES, normalizeCareLang } from './careNotificationEngine';

export const SWEETSPOT_NOTIFICATION_CHANNEL_ID = 'mishil-sweetspot-alerts';
export const SWEETSPOT_LEAD_MINUTES = 15;
export const SWEETSPOT_MIN_FUTURE_MS = 30_000;
export const SWEETSPOT_MAX_HORIZON_MS = 24 * 60 * 60 * 1000;
export const ROUTINE_CONFLICT_WINDOW_MS = 10 * 60 * 1000;
const MAX_BABY_NAME_LEN = 32;

export interface SweetSpotSyncPayload {
  babyName?: string;
  nextSleepEpochMs?: number | null;
  hasValidWakeLog?: boolean;
  needsWakeCalibration?: boolean;
  isOverdue?: boolean;
  isLiveSleeping?: boolean;
  isFuture?: boolean;
  isVipActive?: boolean;
  sweetSpotAlertEnabled?: boolean;
  routineSleepEnabled?: boolean;
  routineTime?: string;
  lang?: CareLang | string;
  sourceRevision?: number;
}

export interface SweetSpotEvaluationResult {
  shouldSchedule: boolean;
  reason: string;
  signature?: string;
  triggerDate?: Date;
  nextSleepDate?: Date;
  content?: {
    title: string;
    body: string;
  };
}

export interface SweetSpotSyncResult {
  action: 'scheduled' | 'unchanged' | 'cancelled' | 'noop';
  reason: string;
  signature?: string;
  triggerEpochMs?: number;
  notificationId?: string;
}

let syncGeneration = 0;
let queueTail: Promise<void> = Promise.resolve();
let isAndroidSweetSpotChannelConfigured = false;
let inFlightAndroidChannelPromise: Promise<boolean> | null = null;

/**
 * Yerel saate göre 22:00–07:00 gece sessiz saat penceresini denetler.
 */
export function isWithinQuietHours(date: Date): boolean {
  const hour = date.getHours();
  return hour >= 22 || hour < 7;
}

/**
 * Tetikleme zamanının sabit akşam rutini (ROUTINE_SLEEP) bildirimi ile ±10 dk çakışıp çakışmadığını denetler.
 */
export function isWithinRoutineConflictWindow(
  triggerDate: Date,
  routineSleepEnabled: boolean,
  routineTime?: string
): boolean {
  if (!routineSleepEnabled) return false;

  const rawTime = String(routineTime || '20:30').trim();
  const match = /^(\d{1,2}):(\d{2})$/.exec(rawTime);
  const parsedHour = match ? parseInt(match[1], 10) : NaN;
  const parsedMinute = match ? parseInt(match[2], 10) : NaN;
  const isValid =
    Number.isInteger(parsedHour) &&
    Number.isInteger(parsedMinute) &&
    parsedHour >= 0 &&
    parsedHour <= 23 &&
    parsedMinute >= 0 &&
    parsedMinute <= 59;

  const hour = isValid ? parsedHour : 20;
  const minute = isValid ? parsedMinute : 30;

  for (const dayOffset of [-1, 0, 1]) {
    const routineDate = new Date(
      triggerDate.getFullYear(),
      triggerDate.getMonth(),
      triggerDate.getDate() + dayOffset,
      hour,
      minute,
      0,
      0
    );
    if (Math.abs(triggerDate.getTime() - routineDate.getTime()) <= ROUTINE_CONFLICT_WINDOW_MS) {
      return true;
    }
  }

  return false;
}

function sanitizeBabyName(rawName: string | undefined, lang: CareLang): string {
  const cleaned = String(rawName || '')
    .replace(/[\r\n\t]+/g, ' ')
    .trim();

  if (!cleaned || GENERIC_BABY_NAMES.has(cleaned)) {
    if (lang === 'en') return 'Your Baby';
    if (lang === 'de') return 'Ihr Baby';
    return 'Bebeğiniz';
  }

  return cleaned.length > MAX_BABY_NAME_LEN ? cleaned.slice(0, MAX_BABY_NAME_LEN).trim() : cleaned;
}

/**
 * TR/EN/DE dillerinde sıfır tıbbi iddialı MışılSpot™ 15 dk öncesi bildirim metnini üretir.
 */
export function formatSweetSpotNotificationContent(
  babyName: string | undefined,
  nextSleepDate: Date,
  lang: CareLang
): { title: string; body: string } {
  const safeName = sanitizeBabyName(babyName, lang);
  const hh = String(nextSleepDate.getHours()).padStart(2, '0');
  const mm = String(nextSleepDate.getMinutes()).padStart(2, '0');
  const hhmm = `${hh}:${mm}`;

  if (lang === 'en') {
    return {
      title: `🌙 Sleep Window Approaching for ${safeName}`,
      body: `MışılSpot™ (${hhmm}) is 15 minutes away. You can start the wind-down routine now.`,
    };
  }

  if (lang === 'de') {
    return {
      title: `🌙 Schlaffenster nähert sich für ${safeName}`,
      body: `MışılSpot™ (${hhmm}) ist in 15 Minuten. Du kannst jetzt mit der Ruhe-Routine beginnen.`,
    };
  }

  return {
    title: `🌙 ${safeName} için Uyku Penceresi Yaklaşıyor`,
    body: `MışılSpot™ saatine (${hhmm}) 15 dakika kaldı. Sakinleştirici rutine başlayabilirsin.`,
  };
}

/**
 * 10 adımlı koruma zinciriyle MışılSpot™ bildiriminin kurulup kurulmayacağını deterministik değerlendirir.
 */
export function evaluateSweetSpotNotification(
  payload: SweetSpotSyncPayload | null | undefined,
  nowDate: Date = new Date()
): SweetSpotEvaluationResult {
  if (!payload || typeof payload !== 'object') {
    return { shouldSchedule: false, reason: 'invalid_payload' };
  }
  if (payload.isVipActive !== true) {
    return { shouldSchedule: false, reason: 'not_vip' };
  }
  if (payload.sweetSpotAlertEnabled === false) {
    return { shouldSchedule: false, reason: 'disabled_by_user' };
  }
  if (payload.isFuture === true) {
    return { shouldSchedule: false, reason: 'pregnancy_mode' };
  }
  if (payload.hasValidWakeLog !== true) {
    return { shouldSchedule: false, reason: 'no_valid_wake_log' };
  }
  if (payload.needsWakeCalibration === true) {
    return { shouldSchedule: false, reason: 'needs_wake_calibration' };
  }
  if (payload.isOverdue === true) {
    return { shouldSchedule: false, reason: 'overdue' };
  }
  if (payload.isLiveSleeping === true) {
    return { shouldSchedule: false, reason: 'live_sleeping' };
  }

  const nextSleepEpochMs = payload.nextSleepEpochMs;
  const nowMs = nowDate.getTime();
  if (
    typeof nextSleepEpochMs !== 'number' ||
    !Number.isFinite(nextSleepEpochMs) ||
    nextSleepEpochMs <= nowMs ||
    nextSleepEpochMs - nowMs > SWEETSPOT_MAX_HORIZON_MS
  ) {
    return { shouldSchedule: false, reason: 'invalid_or_past_trigger' };
  }

  const triggerMs = nextSleepEpochMs - SWEETSPOT_LEAD_MINUTES * 60 * 1000;
  if (triggerMs <= nowMs + SWEETSPOT_MIN_FUTURE_MS) {
    return { shouldSchedule: false, reason: 'invalid_or_past_trigger' };
  }

  const triggerDate = new Date(triggerMs);
  if (isWithinQuietHours(triggerDate)) {
    return { shouldSchedule: false, reason: 'quiet_hours' };
  }

  const routineEnabled = payload.routineSleepEnabled !== false;
  if (isWithinRoutineConflictWindow(triggerDate, routineEnabled, payload.routineTime)) {
    return { shouldSchedule: false, reason: 'routine_conflict' };
  }

  const lang = normalizeCareLang(payload.lang);
  const nextSleepDate = new Date(nextSleepEpochMs);
  const safeName = sanitizeBabyName(payload.babyName, lang);
  const content = formatSweetSpotNotificationContent(safeName, nextSleepDate, lang);
  const signature = `${lang}|${safeName}|${Math.round(nextSleepEpochMs)}|v1`;

  return {
    shouldSchedule: true,
    reason: 'eligible',
    signature,
    triggerDate,
    nextSleepDate,
    content,
  };
}

/**
 * Android 8+ için MışılSpot™ bildirim kanalını tekilleştirerek oluşturur.
 */
export async function ensureAndroidSweetSpotChannelConfigured(): Promise<boolean> {
  if (Platform.OS !== 'android') return false;
  if (isAndroidSweetSpotChannelConfigured) return true;
  if (inFlightAndroidChannelPromise) return inFlightAndroidChannelPromise;

  inFlightAndroidChannelPromise = (async () => {
    try {
      if (typeof Notifications.setNotificationChannelAsync === 'function') {
        const highImp = (Notifications as any).AndroidImportance?.HIGH ?? 4;
        const pubVis = (Notifications as any).AndroidNotificationVisibility?.PUBLIC ?? 1;
        await Notifications.setNotificationChannelAsync(SWEETSPOT_NOTIFICATION_CHANNEL_ID, {
          name: 'MışılSpot™ Uyku Penceresi',
          importance: highImp,
          vibrationPattern: [0, 200, 150, 200],
          sound: 'default',
          lockscreenVisibility: pubVis,
        });
        isAndroidSweetSpotChannelConfigured = true;
        return true;
      }
    } catch (err) {
      console.warn('[SweetSpotNotification] setNotificationChannelAsync hatası:', err);
    } finally {
      inFlightAndroidChannelPromise = null;
    }
    return false;
  })();

  return inFlightAndroidChannelPromise;
}

function enqueueSerialized<T>(fn: () => Promise<T>): Promise<T> {
  const run = queueTail.then(fn, fn);
  queueTail = run.then(
    () => undefined,
    () => undefined
  );
  return run;
}

async function listScheduledSweetSpotNotifications(): Promise<Notifications.NotificationRequest[]> {
  if (typeof Notifications.getAllScheduledNotificationsAsync !== 'function') {
    return [];
  }
  try {
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    return (scheduled || []).filter((n) => Boolean((n?.content?.data as any)?.isMishilSweetSpotNotification));
  } catch (err) {
    console.warn('[SweetSpotNotification] getAllScheduledNotificationsAsync hatası:', err);
    return [];
  }
}

async function cancelSweetSpotList(items: Notifications.NotificationRequest[]): Promise<number> {
  if (typeof Notifications.cancelScheduledNotificationAsync !== 'function') {
    return 0;
  }
  let cancelledCount = 0;
  for (const notif of items) {
    try {
      await Notifications.cancelScheduledNotificationAsync(notif.identifier);
      cancelledCount++;
    } catch {
      // Tekil iptal hatası akışı durdurmaz
    }
  }
  return cancelledCount;
}

/**
 * Yalnızca `isMishilSweetSpotNotification: true` işaretli zamanlanmış bildirimleri temizler.
 * Aşı, atak ve akşam rutini bildirimlerine kesinlikle dokunmaz.
 */
export function cancelSweetSpotNotification(reason = 'manual_cancel'): Promise<SweetSpotSyncResult> {
  if (Platform.OS === 'web') {
    return Promise.resolve({ action: 'noop', reason: 'web_platform' });
  }
  const myGen = ++syncGeneration;
  return enqueueSerialized(async () => {
    if (myGen !== syncGeneration) {
      return { action: 'noop', reason: 'superseded' };
    }
    const existing = await listScheduledSweetSpotNotifications();
    if (myGen !== syncGeneration) {
      return { action: 'noop', reason: 'superseded' };
    }
    if (existing.length === 0) {
      return { action: 'noop', reason };
    }
    const cancelled = await cancelSweetSpotList(existing);
    return {
      action: cancelled > 0 ? 'cancelled' : 'noop',
      reason,
    };
  });
}

/**
 * MışılSpot™ 15 dk önceden bildirimini tek-uçuşlu seri kuyruk ve generation kilidiyle senkronize eder.
 */
export function syncSweetSpotNotification(
  payload: SweetSpotSyncPayload,
  nowDate?: Date
): Promise<SweetSpotSyncResult> {
  if (Platform.OS === 'web') {
    return Promise.resolve({ action: 'noop', reason: 'web_platform' });
  }
  const myGen = ++syncGeneration;

  return enqueueSerialized(async () => {
    try {
      if (myGen !== syncGeneration) {
        return { action: 'noop', reason: 'superseded' };
      }

      const evalRes = evaluateSweetSpotNotification(payload, nowDate || new Date());
      if (!evalRes.shouldSchedule || !evalRes.triggerDate || !evalRes.content || !evalRes.signature) {
        const existing = await listScheduledSweetSpotNotifications();
        if (myGen !== syncGeneration) {
          return { action: 'noop', reason: 'superseded' };
        }
        if (existing.length > 0) {
          await cancelSweetSpotList(existing);
          return { action: 'cancelled', reason: evalRes.reason };
        }
        return { action: 'noop', reason: evalRes.reason };
      }

      const { status: existingPerm } = await Notifications.getPermissionsAsync();
      let finalPerm = existingPerm;
      if (existingPerm !== 'granted' && typeof Notifications.requestPermissionsAsync === 'function') {
        const reqRes = await Notifications.requestPermissionsAsync();
        finalPerm = reqRes.status;
      }
      if (myGen !== syncGeneration) {
        return { action: 'noop', reason: 'superseded' };
      }
      // İzin reddedilmişse mevcut kayıtları sessizce silme (Care & Universal motorlarıyla ortak davranış)
      if (finalPerm !== 'granted') {
        return { action: 'noop', reason: 'permission_denied' };
      }

      const existing = await listScheduledSweetSpotNotifications();
      if (myGen !== syncGeneration) {
        return { action: 'noop', reason: 'superseded' };
      }

      if (existing.length === 1) {
        const existingSig = (existing[0]?.content?.data as any)?.sweetSpotSignature;
        if (existingSig === evalRes.signature) {
          return {
            action: 'unchanged',
            reason: 'already_scheduled',
            signature: evalRes.signature,
            triggerEpochMs: evalRes.triggerDate.getTime(),
            notificationId: existing[0].identifier,
          };
        }
      }

      if (existing.length > 0) {
        const cancelledCount = await cancelSweetSpotList(existing);
        if (myGen !== syncGeneration) {
          return { action: 'noop', reason: 'superseded' };
        }
        if (cancelledCount < existing.length) {
          const remaining = await listScheduledSweetSpotNotifications();
          if (remaining.length > 0) {
            return { action: 'noop', reason: 'cancel_incomplete' };
          }
        }
      }

      if (Platform.OS === 'android') {
        await ensureAndroidSweetSpotChannelConfigured();
        if (myGen !== syncGeneration) {
          return { action: 'noop', reason: 'superseded' };
        }
      }

      const contentPayload: Record<string, any> = {
        title: evalRes.content.title,
        body: evalRes.content.body,
        sound: true,
        data: {
          isMishilSweetSpotNotification: true,
          careType: 'SWEETSPOT_15M',
          targetScreen: 'sleepView',
          sweetSpotSignature: evalRes.signature,
          nextSleepEpochMs: payload.nextSleepEpochMs,
        },
      };
      if (Platform.OS === 'android') {
        contentPayload.channelId = SWEETSPOT_NOTIFICATION_CHANNEL_ID;
      }

      const scheduledId = await Notifications.scheduleNotificationAsync({
        content: contentPayload as any,
        trigger: {
          type: Notifications.SchedulableTriggerInputTypes.DATE,
          date: evalRes.triggerDate,
        },
      });

      // Schedule beklerken daha yeni bir snapshot geldiyse az önce kurulan stale bildirimi hemen temizle
      if (myGen !== syncGeneration) {
        if (scheduledId && typeof Notifications.cancelScheduledNotificationAsync === 'function') {
          await Notifications.cancelScheduledNotificationAsync(scheduledId).catch(() => {});
        }
        return { action: 'noop', reason: 'superseded' };
      }

      return {
        action: 'scheduled',
        reason: 'scheduled',
        signature: evalRes.signature,
        triggerEpochMs: evalRes.triggerDate.getTime(),
        notificationId: scheduledId,
      };
    } catch (err) {
      console.warn('[SweetSpotNotification] syncSweetSpotNotification hatası:', err);
      return { action: 'noop', reason: 'schedule_error' };
    }
  });
}

/**
 * Bildirime tıklandığında bunun bir MışılSpot™ 15 dk uyarısı olup olmadığını saptar.
 */
export function extractSweetSpotTapFromResponse(response: any): boolean {
  try {
    const data = response?.notification?.request?.content?.data;
    return Boolean(data && data.isMishilSweetSpotNotification === true);
  } catch {
    return false;
  }
}

export function __resetSweetSpotNotificationEngineForTests(): void {
  syncGeneration = 0;
  queueTail = Promise.resolve();
  isAndroidSweetSpotChannelConfigured = false;
  inFlightAndroidChannelPromise = null;
}
