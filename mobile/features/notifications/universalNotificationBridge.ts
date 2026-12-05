import * as Notifications from 'expo-notifications';
import { Platform } from 'react-native';

export const UNIVERSAL_BRIDGE_VERSION = 1;
export const UNIVERSAL_MAX_PER_GROUP = 10;
export const UNIVERSAL_MAX_TOTAL = 40;
// iOS 64 güvenli yerel bildirim bütçesi: CARE_WINDOW_DAYS (14) + SweetSpot (1) + UNIVERSAL_MAX_TOTAL (40) = 55 <= 64
export const IOS_SAFE_TOTAL_CAP = 55;
export const UNIVERSAL_MIN_FUTURE_MS = 30_000;
export const UNIVERSAL_MAX_HORIZON_MS = 30 * 24 * 60 * 60 * 1000;
export const UNIVERSAL_MAX_TITLE_LEN = 80;
export const UNIVERSAL_MAX_BODY_LEN = 240;
export const UNIVERSAL_MAX_PAYLOAD_BYTES = 16_384;

export const GROUP_TAG_REGEX = /^[a-z][a-z0-9_-]{1,39}$/;
export const ITEM_ID_REGEX = /^[a-zA-Z0-9._:-]{1,64}$/;
export const RESERVED_GROUP_TAGS = new Set([
  'care',
  'sweetspot',
  'campaign',
  'all',
  'system',
  'default_care',
]);

export const ALLOWED_UNIVERSAL_ROUTES = [
  'home',
  'sweetspot',
  'timeline',
  'sounds',
  'coach',
  'analytics',
  'settings',
  'family',
] as const;

export type UniversalNotificationRoute = (typeof ALLOWED_UNIVERSAL_ROUTES)[number];
export type UniversalChannelKey = 'default' | 'reminders' | 'gentle';

export const ANDROID_CHANNEL_MAP: Record<
  UniversalChannelKey,
  { channelId: string; name: string; importanceKey: 'HIGH' | 'DEFAULT' }
> = {
  default: {
    channelId: 'mishil-universal-default',
    name: 'Mışıl Genel Hatırlatmalar',
    importanceKey: 'HIGH',
  },
  reminders: {
    channelId: 'mishil-universal-reminders',
    name: 'Mışıl Bakım & Rutin Uyarıları',
    importanceKey: 'HIGH',
  },
  gentle: {
    channelId: 'mishil-universal-gentle',
    name: 'Mışıl Nazik İpuçları',
    importanceKey: 'DEFAULT',
  },
};

export interface UniversalNotificationItemInput {
  id: string;
  title: string;
  body: string;
  triggerEpochMs: number;
  targetTab?: UniversalNotificationRoute | string;
}

export interface UniversalSyncGroupPayload {
  groupTag: string;
  items: UniversalNotificationItemInput[];
  channelKey?: UniversalChannelKey | string;
  requiresVip?: boolean;
  isVipActive?: boolean;
}

export interface NormalizedUniversalItem {
  id: string;
  title: string;
  body: string;
  triggerEpochMs: number;
  targetTab: UniversalNotificationRoute;
}

export interface UniversalSyncResult {
  ok: boolean;
  action: 'scheduled' | 'unchanged' | 'cancelled' | 'rejected' | 'noop';
  reason: string;
  groupTag?: string;
  scheduledCount?: number;
  cancelledCount?: number;
  signature?: string;
}

export interface UniversalTapClaim {
  shouldHandle: boolean;
  dedupKey: string;
  groupTag: string;
  itemId: string;
  targetTab: UniversalNotificationRoute;
}

const ROOT_ALLOWED_KEYS = new Set(['groupTag', 'items', 'channelKey', 'requiresVip', 'isVipActive']);
const ITEM_ALLOWED_KEYS = new Set(['id', 'title', 'body', 'triggerEpochMs', 'targetTab']);
const CONTROL_CHAR_REGEX = /[\u0000-\u0009\u000B\u000C\u000E-\u001F\u007F]/;

let queueTail: Promise<void> = Promise.resolve();
let globalAllResetGen = 0;
let vipResetGen = 0;
const groupGenerations = new Map<string, number>();
const configuredAndroidChannels = new Set<string>();
const inFlightAndroidChannels = new Map<string, Promise<boolean>>();
const handledUniversalTapKeys = new Set<string>();

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
}

function utf8ByteLength(str: string): number {
  try {
    if (typeof TextEncoder !== 'undefined') {
      return new TextEncoder().encode(str).length;
    }
  } catch {
    // Fallback below
  }
  return unescape(encodeURIComponent(str)).length;
}

function nextGroupGeneration(groupTag: string): number {
  const next = (groupGenerations.get(groupTag) || 0) + 1;
  groupGenerations.set(groupTag, next);
  return next;
}

function currentGroupGeneration(groupTag: string): number {
  return groupGenerations.get(groupTag) || 0;
}

function enqueueGlobal<T>(fn: () => Promise<T>): Promise<T> {
  const run = queueTail.then(fn, fn);
  queueTail = run.then(
    () => undefined,
    () => undefined
  );
  return run;
}

export function normalizeUniversalRoute(raw: unknown): UniversalNotificationRoute {
  if (typeof raw === 'string') {
    const clean = raw.trim() as UniversalNotificationRoute;
    if ((ALLOWED_UNIVERSAL_ROUTES as readonly string[]).includes(clean)) {
      return clean;
    }
  }
  return 'home';
}

export function isValidGroupTag(raw: unknown): raw is string {
  return (
    typeof raw === 'string' &&
    GROUP_TAG_REGEX.test(raw) &&
    !RESERVED_GROUP_TAGS.has(raw)
  );
}

function sanitizeNotificationText(
  raw: unknown,
  maxCodePoints: number,
  allowNewlines: boolean
): { ok: true; text: string } | { ok: false; reason: string } {
  if (typeof raw !== 'string') {
    return { ok: false, reason: 'invalid_text_type' };
  }
  if (CONTROL_CHAR_REGEX.test(raw)) {
    return { ok: false, reason: 'control_chars_forbidden' };
  }
  let normalized = raw.normalize('NFC');
  normalized = allowNewlines
    ? normalized.replace(/\r\n|\r/g, '\n')
    : normalized.replace(/[\r\n]+/g, ' ');
  normalized = normalized.trim();
  if (!normalized) {
    return { ok: false, reason: 'empty_text' };
  }
  const codePointLen = Array.from(normalized).length;
  if (codePointLen > maxCodePoints) {
    return { ok: false, reason: 'text_too_long' };
  }
  return { ok: true, text: normalized };
}

export type UniversalPayloadValidationResult =
  | {
      valid: true;
      groupTag: string;
      channelKey: UniversalChannelKey;
      requiresVip: boolean;
      isVipActive: boolean;
      items: NormalizedUniversalItem[];
      signature: string;
    }
  | {
      valid: false;
      reason: string;
      groupTag?: string;
    };

/**
 * WebView'den gelen `LOCAL_NOTIF_SYNC_GROUP` yükünü sıkı şema, boyut, metin, zaman ve allowlist kurallarıyla doğrular.
 */
export function validateUniversalSyncPayload(
  rawPayload: unknown,
  nowDate: Date = new Date()
): UniversalPayloadValidationResult {
  if (!isPlainObject(rawPayload)) {
    return { valid: false, reason: 'invalid_payload' };
  }

  let serialized = '';
  try {
    serialized = JSON.stringify(rawPayload);
  } catch {
    return { valid: false, reason: 'unserializable_payload' };
  }
  if (utf8ByteLength(serialized) > UNIVERSAL_MAX_PAYLOAD_BYTES) {
    return { valid: false, reason: 'payload_too_large' };
  }

  for (const key of Object.keys(rawPayload)) {
    if (!ROOT_ALLOWED_KEYS.has(key)) {
      return { valid: false, reason: 'unknown_root_field' };
    }
  }

  const groupTag = rawPayload.groupTag;
  if (!isValidGroupTag(groupTag)) {
    return { valid: false, reason: 'invalid_group_tag' };
  }

  let channelKey: UniversalChannelKey = 'default';
  if (rawPayload.channelKey !== undefined) {
    if (
      typeof rawPayload.channelKey !== 'string' ||
      !Object.prototype.hasOwnProperty.call(ANDROID_CHANNEL_MAP, rawPayload.channelKey)
    ) {
      return { valid: false, reason: 'invalid_channel_key', groupTag };
    }
    channelKey = rawPayload.channelKey as UniversalChannelKey;
  }

  let requiresVip = true;
  if (rawPayload.requiresVip !== undefined) {
    if (typeof rawPayload.requiresVip !== 'boolean') {
      return { valid: false, reason: 'invalid_requires_vip', groupTag };
    }
    requiresVip = rawPayload.requiresVip;
  }

  let isVipActive = false;
  if (rawPayload.isVipActive !== undefined) {
    if (typeof rawPayload.isVipActive !== 'boolean') {
      return { valid: false, reason: 'invalid_is_vip_active', groupTag };
    }
    isVipActive = rawPayload.isVipActive;
  }

  if (!Array.isArray(rawPayload.items)) {
    return { valid: false, reason: 'invalid_items_array', groupTag };
  }
  if (rawPayload.items.length > UNIVERSAL_MAX_PER_GROUP) {
    return { valid: false, reason: 'group_quota_exceeded', groupTag };
  }

  const nowMs = nowDate.getTime();
  const normalizedItems: NormalizedUniversalItem[] = [];
  const seenIds = new Set<string>();

  for (const rawItem of rawPayload.items) {
    if (!isPlainObject(rawItem)) {
      return { valid: false, reason: 'invalid_item_object', groupTag };
    }
    for (const k of Object.keys(rawItem)) {
      if (!ITEM_ALLOWED_KEYS.has(k)) {
        return { valid: false, reason: 'unknown_item_field', groupTag };
      }
    }

    const id = rawItem.id;
    if (typeof id !== 'string' || !ITEM_ID_REGEX.test(id)) {
      return { valid: false, reason: 'invalid_item_id', groupTag };
    }
    if (seenIds.has(id)) {
      return { valid: false, reason: 'duplicate_item_id', groupTag };
    }
    seenIds.add(id);

    const titleCheck = sanitizeNotificationText(rawItem.title, UNIVERSAL_MAX_TITLE_LEN, false);
    if (!titleCheck.ok) {
      return { valid: false, reason: `invalid_title_${titleCheck.reason}`, groupTag };
    }
    const bodyCheck = sanitizeNotificationText(rawItem.body, UNIVERSAL_MAX_BODY_LEN, true);
    if (!bodyCheck.ok) {
      return { valid: false, reason: `invalid_body_${bodyCheck.reason}`, groupTag };
    }

    const triggerEpochMs = rawItem.triggerEpochMs;
    if (
      typeof triggerEpochMs !== 'number' ||
      !Number.isSafeInteger(triggerEpochMs) ||
      triggerEpochMs < nowMs + UNIVERSAL_MIN_FUTURE_MS ||
      triggerEpochMs > nowMs + UNIVERSAL_MAX_HORIZON_MS
    ) {
      return { valid: false, reason: 'invalid_trigger_time', groupTag };
    }

    let targetTab: UniversalNotificationRoute = 'home';
    if (rawItem.targetTab !== undefined) {
      if (
        typeof rawItem.targetTab !== 'string' ||
        !(ALLOWED_UNIVERSAL_ROUTES as readonly string[]).includes(rawItem.targetTab)
      ) {
        return { valid: false, reason: 'invalid_target_tab', groupTag };
      }
      targetTab = rawItem.targetTab as UniversalNotificationRoute;
    }

    normalizedItems.push({
      id,
      title: titleCheck.text,
      body: bodyCheck.text,
      triggerEpochMs,
      targetTab,
    });
  }

  const canonicalSorted = [...normalizedItems].sort((a, b) => {
    if (a.id !== b.id) return a.id < b.id ? -1 : 1;
    return a.triggerEpochMs - b.triggerEpochMs;
  });

  const signature = JSON.stringify({
    v: UNIVERSAL_BRIDGE_VERSION,
    groupTag,
    channelKey,
    requiresVip,
    items: canonicalSorted,
  });

  return {
    valid: true,
    groupTag,
    channelKey,
    requiresVip,
    isVipActive,
    items: canonicalSorted,
    signature,
  };
}

export async function ensureAndroidUniversalChannelConfigured(
  channelKey: UniversalChannelKey
): Promise<boolean> {
  if (Platform.OS !== 'android') return false;
  const spec = ANDROID_CHANNEL_MAP[channelKey] || ANDROID_CHANNEL_MAP.default;
  if (configuredAndroidChannels.has(spec.channelId)) return true;

  const existingPromise = inFlightAndroidChannels.get(spec.channelId);
  if (existingPromise) return existingPromise;

  const p = (async () => {
    try {
      if (typeof Notifications.setNotificationChannelAsync === 'function') {
        const imp =
          spec.importanceKey === 'HIGH'
            ? ((Notifications as any).AndroidImportance?.HIGH ?? 4)
            : ((Notifications as any).AndroidImportance?.DEFAULT ?? 3);
        const pubVis = (Notifications as any).AndroidNotificationVisibility?.PUBLIC ?? 1;
        await Notifications.setNotificationChannelAsync(spec.channelId, {
          name: spec.name,
          importance: imp,
          vibrationPattern: spec.importanceKey === 'HIGH' ? [0, 200, 150, 200] : [0, 180],
          sound: 'default',
          lockscreenVisibility: pubVis,
        });
        configuredAndroidChannels.add(spec.channelId);
        return true;
      }
    } catch (err) {
      console.warn('[UniversalNotifBridge] setNotificationChannelAsync hatası:', err);
    } finally {
      inFlightAndroidChannels.delete(spec.channelId);
    }
    return false;
  })();

  inFlightAndroidChannels.set(spec.channelId, p);
  return p;
}

async function listAllScheduledSafe(): Promise<{
  ok: boolean;
  items: Notifications.NotificationRequest[];
}> {
  if (typeof Notifications.getAllScheduledNotificationsAsync !== 'function') {
    return { ok: true, items: [] };
  }
  try {
    const items = await Notifications.getAllScheduledNotificationsAsync();
    return { ok: true, items: Array.isArray(items) ? items : [] };
  } catch (err) {
    console.warn('[UniversalNotifBridge] getAllScheduledNotificationsAsync hatası:', err);
    return { ok: false, items: [] };
  }
}

async function cancelRequestsById(items: Notifications.NotificationRequest[]): Promise<number> {
  if (typeof Notifications.cancelScheduledNotificationAsync !== 'function') {
    return 0;
  }
  let count = 0;
  for (const item of items) {
    try {
      await Notifications.cancelScheduledNotificationAsync(item.identifier);
      count++;
    } catch {
      // Tekil hata sonrası remaining kontrolü yapılır
    }
  }
  return count;
}

async function cancelIdsRollback(ids: string[]): Promise<void> {
  if (typeof Notifications.cancelScheduledNotificationAsync !== 'function') return;
  for (const id of ids) {
    try {
      await Notifications.cancelScheduledNotificationAsync(id);
    } catch {
      // Best-effort rollback
    }
  }
}

async function restorePreviousSnapshots(
  snapshots: Notifications.NotificationRequest[],
  nowMs: number = Date.now()
): Promise<boolean> {
  if (typeof Notifications.scheduleNotificationAsync !== 'function' || snapshots.length === 0) {
    return snapshots.length === 0;
  }
  let restoredAll = true;
  for (const prev of snapshots) {
    try {
      const rawDate = (prev?.trigger as any)?.date;
      const trigMs = rawDate ? new Date(rawDate).getTime() : NaN;
      if (!Number.isFinite(trigMs) || trigMs <= nowMs + 5_000) {
        restoredAll = false;
        continue;
      }
      await Notifications.scheduleNotificationAsync({
        content: prev.content as any,
        trigger: {
          type: Notifications.SchedulableTriggerInputTypes.DATE,
          date: new Date(trigMs),
        },
      });
    } catch {
      restoredAll = false;
    }
  }
  return restoredAll;
}

/**
 * Evrensel bildirim grubunu global seri kuyruk, kota, idempotency ve generation korumasıyla senkronize eder.
 */
export function syncUniversalNotificationGroup(
  rawPayload: UniversalSyncGroupPayload | unknown,
  nowDate?: Date
): Promise<UniversalSyncResult> {
  if (Platform.OS === 'web') {
    return Promise.resolve({ ok: false, action: 'noop', reason: 'web_platform' });
  }

  const check = validateUniversalSyncPayload(rawPayload, nowDate || new Date());
  if (!check.valid) {
    return Promise.resolve({
      ok: false,
      action: 'rejected',
      reason: check.reason,
      groupTag: check.groupTag,
    });
  }

  const { groupTag, channelKey, requiresVip, isVipActive, items, signature } = check;
  const myGroupGen = nextGroupGeneration(groupTag);
  const myAllGen = globalAllResetGen;
  const myVipGen = vipResetGen;

  const isSuperseded = () =>
    myGroupGen !== currentGroupGeneration(groupTag) ||
    myAllGen !== globalAllResetGen ||
    (requiresVip && myVipGen !== vipResetGen);

  return enqueueGlobal(async () => {
    try {
      if (isSuperseded()) {
        return { ok: false, action: 'noop', reason: 'superseded', groupTag };
      }

      const inventory = await listAllScheduledSafe();
      if (!inventory.ok) {
        return { ok: false, action: 'noop', reason: 'inventory_read_error', groupTag };
      }
      if (isSuperseded()) {
        return { ok: false, action: 'noop', reason: 'superseded', groupTag };
      }

      const thisGroup = inventory.items.filter((n) => {
        const d = n?.content?.data as any;
        return d && d.isMishilUniversalNotification === true && d.owner === 'universal' && d.groupTag === groupTag;
      });

      // VIP kapısı kapalıysa mevcut grubu temizle ve çık
      if (requiresVip && !isVipActive) {
        if (thisGroup.length === 0) {
          return { ok: false, action: 'noop', reason: 'not_vip', groupTag, cancelledCount: 0 };
        }
        const cancelled = await cancelRequestsById(thisGroup);
        if (cancelled < thisGroup.length) {
          const after = await listAllScheduledSafe();
          const stillLeft = after.items.filter((n) => {
            const d = n?.content?.data as any;
            return d && d.isMishilUniversalNotification === true && d.groupTag === groupTag;
          });
          if (stillLeft.length > 0) {
            return { ok: false, action: 'noop', reason: 'cancel_incomplete', groupTag, cancelledCount: cancelled };
          }
        }
        return { ok: false, action: 'cancelled', reason: 'not_vip', groupTag, cancelledCount: cancelled };
      }

      // Boş liste -> grubu temizle
      if (items.length === 0) {
        if (thisGroup.length === 0) {
          return { ok: true, action: 'noop', reason: 'cleared', groupTag, cancelledCount: 0 };
        }
        const cancelled = await cancelRequestsById(thisGroup);
        if (cancelled < thisGroup.length) {
          const after = await listAllScheduledSafe();
          const stillLeft = after.items.filter((n) => {
            const d = n?.content?.data as any;
            return d && d.isMishilUniversalNotification === true && d.groupTag === groupTag;
          });
          if (stillLeft.length > 0) {
            return { ok: false, action: 'noop', reason: 'cancel_incomplete', groupTag, cancelledCount: cancelled };
          }
        }
        return { ok: true, action: 'cancelled', reason: 'cleared', groupTag, cancelledCount: cancelled };
      }

      // İdempotency: aynı imza ve aynı sayıda bekleyen kayıt zaten varsa dokunma
      if (
        thisGroup.length === items.length &&
        thisGroup.every((n) => (n?.content?.data as any)?.groupSignature === signature)
      ) {
        return {
          ok: true,
          action: 'unchanged',
          reason: 'already_scheduled',
          groupTag,
          scheduledCount: thisGroup.length,
          signature,
        };
      }

      // Kota denetimi: grup değişmeden önce diğer universal + Care/SweetSpot toplamıyla iOS 64 güvenli tavanı kontrol edilir
      const otherUniversal = inventory.items.filter((n) => {
        const d = n?.content?.data as any;
        return d && d.isMishilUniversalNotification === true && d.owner === 'universal' && d.groupTag !== groupTag;
      });
      const nonUniversal = inventory.items.filter((n) => {
        const d = n?.content?.data as any;
        return !(d && d.isMishilUniversalNotification === true && d.owner === 'universal');
      });

      if (
        otherUniversal.length + items.length > UNIVERSAL_MAX_TOTAL ||
        otherUniversal.length + nonUniversal.length + items.length > IOS_SAFE_TOTAL_CAP
      ) {
        return { ok: false, action: 'rejected', reason: 'quota_exceeded', groupTag };
      }

      // İzin kontrolü: reddedilmişse mevcut kayıtları sessizce silme, açıkça permission_denied dön
      const { status: existingPerm } = await Notifications.getPermissionsAsync();
      let finalPerm = existingPerm;
      if (existingPerm !== 'granted' && typeof Notifications.requestPermissionsAsync === 'function') {
        const reqRes = await Notifications.requestPermissionsAsync();
        finalPerm = reqRes.status;
      }
      if (isSuperseded()) {
        return { ok: false, action: 'noop', reason: 'superseded', groupTag };
      }
      if (finalPerm !== 'granted') {
        return { ok: false, action: 'noop', reason: 'permission_denied', groupTag };
      }

      if (Platform.OS === 'android') {
        await ensureAndroidUniversalChannelConfigured(channelKey);
        if (isSuperseded()) {
          return { ok: false, action: 'noop', reason: 'superseded', groupTag };
        }
      }

      // Önce eski grup kayıtlarını temizle; kısmi iptal hatasında çift bildirim kurma
      const previousSnapshots = thisGroup.map((n) => ({
        ...n,
        content: n.content ? { ...n.content, data: n.content.data ? { ...(n.content.data as any) } : undefined } : n.content,
      }));
      if (thisGroup.length > 0) {
        const cancelled = await cancelRequestsById(thisGroup);
        if (isSuperseded()) {
          return { ok: false, action: 'noop', reason: 'superseded', groupTag };
        }
        if (cancelled < thisGroup.length) {
          const after = await listAllScheduledSafe();
          const stillLeft = after.items.filter((n) => {
            const d = n?.content?.data as any;
            return d && d.isMishilUniversalNotification === true && d.groupTag === groupTag;
          });
          if (stillLeft.length > 0) {
            const stillLeftIds = new Set(stillLeft.map((n) => n.identifier));
            const cancelledSnapshots = previousSnapshots.filter((snap) => !stillLeftIds.has(snap.identifier));
            if (cancelledSnapshots.length > 0 && !isSuperseded()) {
              await restorePreviousSnapshots(cancelledSnapshots, (nowDate || new Date()).getTime());
            }
            return { ok: false, action: 'noop', reason: 'cancel_incomplete', groupTag, cancelledCount: cancelled };
          }
        }
      }

      // Yeni bildirimleri kur; ortada hata olursa yeni kurulanları temizleyip önceki grubu geri yükle
      const channelSpec = ANDROID_CHANNEL_MAP[channelKey];
      const createdIds: string[] = [];

      for (const item of items) {
        if (isSuperseded()) {
          await cancelIdsRollback(createdIds);
          return { ok: false, action: 'noop', reason: 'superseded', groupTag };
        }
        try {
          const contentPayload: Record<string, any> = {
            title: item.title,
            body: item.body,
            sound: true,
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag,
              itemId: item.id,
              groupSignature: signature,
              targetTab: item.targetTab,
              requiresVip,
            },
          };
          if (Platform.OS === 'android') {
            contentPayload.channelId = channelSpec.channelId;
          }

          const newId = await Notifications.scheduleNotificationAsync({
            content: contentPayload as any,
            trigger: {
              type: Notifications.SchedulableTriggerInputTypes.DATE,
              date: new Date(item.triggerEpochMs),
            },
          });
          if (newId) createdIds.push(newId);

          if (isSuperseded()) {
            await cancelIdsRollback(createdIds);
            return { ok: false, action: 'noop', reason: 'superseded', groupTag };
          }
        } catch (err) {
          console.warn('[UniversalNotifBridge] scheduleNotificationAsync hatası:', err);
          await cancelIdsRollback(createdIds);
          await restorePreviousSnapshots(previousSnapshots, (nowDate || new Date()).getTime());
          return { ok: false, action: 'noop', reason: 'schedule_error', groupTag };
        }
      }

      return {
        ok: true,
        action: 'scheduled',
        reason: 'scheduled',
        groupTag,
        scheduledCount: createdIds.length,
        signature,
      };
    } catch (err) {
      console.warn('[UniversalNotifBridge] syncUniversalNotificationGroup hatası:', err);
      return { ok: false, action: 'noop', reason: 'unexpected_error', groupTag };
    }
  });
}

/**
 * Yalnızca belirtilen `groupTag` grubuna ait evrensel bildirimleri iptal eder.
 */
export function cancelUniversalNotificationGroup(
  rawGroupTag: string,
  reason = 'group_cancelled'
): Promise<UniversalSyncResult> {
  if (Platform.OS === 'web') {
    return Promise.resolve({ ok: false, action: 'noop', reason: 'web_platform' });
  }
  if (!isValidGroupTag(rawGroupTag)) {
    return Promise.resolve({ ok: false, action: 'rejected', reason: 'invalid_group_tag' });
  }

  const groupTag = rawGroupTag;
  const myGroupGen = nextGroupGeneration(groupTag);
  const myAllGen = globalAllResetGen;

  return enqueueGlobal(async () => {
    if (myGroupGen !== currentGroupGeneration(groupTag) || myAllGen !== globalAllResetGen) {
      return { ok: false, action: 'noop', reason: 'superseded', groupTag };
    }

    const inventory = await listAllScheduledSafe();
    if (!inventory.ok) {
      return { ok: false, action: 'noop', reason: 'inventory_read_error', groupTag };
    }

    const matching = inventory.items.filter((n) => {
      const d = n?.content?.data as any;
      return d && d.isMishilUniversalNotification === true && d.owner === 'universal' && d.groupTag === groupTag;
    });
    if (matching.length === 0) {
      return { ok: true, action: 'noop', reason, groupTag, cancelledCount: 0 };
    }

    const cancelled = await cancelRequestsById(matching);
    if (cancelled < matching.length) {
      const after = await listAllScheduledSafe();
      const stillLeft = after.items.filter((n) => {
        const d = n?.content?.data as any;
        return d && d.isMishilUniversalNotification === true && d.groupTag === groupTag;
      });
      if (stillLeft.length > 0) {
        return { ok: false, action: 'noop', reason: 'cancel_incomplete', groupTag, cancelledCount: cancelled };
      }
    }

    return { ok: true, action: 'cancelled', reason, groupTag, cancelledCount: cancelled };
  });
}

/**
 * VIP bitişinde (`vipOnly: true`) yalnızca VIP gerektiren evrensel bildirimleri,
 * veya `vipOnly: false` iken tüm evrensel bildirimleri global kuyruk içinden temizler.
 */
export function cancelAllUniversalNotifications(
  reason = 'vip_expired',
  opts?: { vipOnly?: boolean }
): Promise<UniversalSyncResult> {
  if (Platform.OS === 'web') {
    return Promise.resolve({ ok: false, action: 'noop', reason: 'web_platform' });
  }
  const vipOnly = opts?.vipOnly !== false;
  if (vipOnly) {
    vipResetGen += 1;
  } else {
    globalAllResetGen += 1;
  }

  return enqueueGlobal(async () => {
    const inventory = await listAllScheduledSafe();
    if (!inventory.ok) {
      return { ok: false, action: 'noop', reason: 'inventory_read_error' };
    }

    const targets = inventory.items.filter((n) => {
      const d = n?.content?.data as any;
      if (!d || d.isMishilUniversalNotification !== true || d.owner !== 'universal') {
        return false;
      }
      if (vipOnly) {
        return d.requiresVip !== false;
      }
      return true;
    });

    if (targets.length === 0) {
      return { ok: true, action: 'noop', reason, cancelledCount: 0 };
    }

    const cancelled = await cancelRequestsById(targets);
    return {
      ok: cancelled === targets.length,
      action: cancelled > 0 ? 'cancelled' : 'noop',
      reason: cancelled < targets.length ? 'cancel_incomplete' : reason,
      cancelledCount: cancelled,
    };
  });
}

/**
 * Evrensel bildirime tıklama yanıtını soğuk başlangıç + canlı dinleyici arasında tekilleştirir
 * ve hedef sekmeyi ikinci kez allowlist'ten geçirir.
 */
export function claimUniversalNotificationTap(response: any): UniversalTapClaim | null {
  try {
    const req = response?.notification?.request;
    const data = req?.content?.data;
    if (!data || data.isMishilUniversalNotification !== true || data.owner !== 'universal') {
      return null;
    }
    const groupTag = typeof data.groupTag === 'string' ? data.groupTag : 'unknown';
    const itemId = typeof data.itemId === 'string' ? data.itemId : 'unknown';
    const targetTab = normalizeUniversalRoute(data.targetTab);
    const notifId = typeof req?.identifier === 'string' ? req.identifier.trim() : '';
    const dedupKey = notifId || `${groupTag}:${itemId}:${targetTab}`;

    if (handledUniversalTapKeys.has(dedupKey)) {
      return {
        shouldHandle: false,
        dedupKey,
        groupTag,
        itemId,
        targetTab,
      };
    }

    handledUniversalTapKeys.add(dedupKey);
    return {
      shouldHandle: true,
      dedupKey,
      groupTag,
      itemId,
      targetTab,
    };
  } catch {
    return null;
  }
}

export function __resetUniversalNotificationBridgeForTests(): void {
  queueTail = Promise.resolve();
  globalAllResetGen = 0;
  vipResetGen = 0;
  groupGenerations.clear();
  configuredAndroidChannels.clear();
  inFlightAndroidChannels.clear();
  handledUniversalTapKeys.clear();
}
