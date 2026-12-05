// @ts-nocheck
const fs = require('fs');
const path = require('path');
const ts = require('typescript');

function loadUniversalHarness(overrides = {}) {
  const scheduledStore = overrides.initialScheduled ? [...overrides.initialScheduled] : [];
  const cancelCalls = [];
  const scheduleCalls = [];
  const channelCalls = [];
  let seq = 0;
  let scheduleCounter = 0;

  const notificationsMock = {
    SchedulableTriggerInputTypes: { DATE: 'date' },
    AndroidImportance: { HIGH: 4, DEFAULT: 3 },
    AndroidNotificationVisibility: { PUBLIC: 1 },
    getPermissionsAsync: async () => ({ status: overrides.permStatus || 'granted' }),
    requestPermissionsAsync: async () => ({ status: overrides.reqPermStatus || overrides.permStatus || 'granted' }),
    getAllScheduledNotificationsAsync: async () => {
      if (overrides.onGetAll) await overrides.onGetAll();
      return [...scheduledStore];
    },
    cancelScheduledNotificationAsync: async (id) => {
      if (overrides.failCancelIds && overrides.failCancelIds.has(id)) {
        throw new Error(`Simulated cancel failure for ${id}`);
      }
      if (overrides.failCancel) {
        throw new Error('Simulated cancel failure');
      }
      cancelCalls.push(id);
      const idx = scheduledStore.findIndex((item) => item.identifier === id);
      if (idx !== -1) scheduledStore.splice(idx, 1);
    },
    scheduleNotificationAsync: async (req) => {
      scheduleCounter += 1;
      if (overrides.onSchedule) await overrides.onSchedule(req, scheduleCounter);
      if (overrides.failOnScheduleNumber && scheduleCounter === overrides.failOnScheduleNumber) {
        throw new Error('Simulated schedule failure');
      }
      seq += 1;
      const id = `univ-mock-${seq}`;
      const record = { identifier: id, content: req.content, trigger: req.trigger };
      scheduledStore.push(record);
      scheduleCalls.push(record);
      return id;
    },
    setNotificationChannelAsync: async (channelId, cfg) => {
      channelCalls.push({ channelId, cfg });
    },
  };

  const universalPath = path.resolve(__dirname, '../features/notifications/universalNotificationBridge.ts');
  const carePath = path.resolve(__dirname, '../features/notifications/careNotificationEngine.ts');

  const transpile = (fp) =>
    ts.transpileModule(fs.readFileSync(fp, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText;

  const universalMod = { exports: {} };
  const universalFn = new Function('exports', 'require', 'module', '__filename', '__dirname', transpile(universalPath));
  universalFn(
    universalMod.exports,
    (id) => {
      if (id === 'expo-notifications') return notificationsMock;
      if (id === 'react-native') return { Platform: { OS: overrides.platformOS || 'ios' } };
      return require(id);
    },
    universalMod,
    universalPath,
    path.dirname(universalPath)
  );

  const careMod = { exports: {} };
  const careFn = new Function('exports', 'require', 'module', '__filename', '__dirname', transpile(carePath));
  careFn(
    careMod.exports,
    (id) => {
      if (id === 'expo-notifications') return notificationsMock;
      if (id === 'react-native') return { Platform: { OS: overrides.platformOS || 'ios' } };
      if (id === './universalNotificationBridge') return universalMod.exports;
      if (id === '@react-native-async-storage/async-storage') {
        const storageImpl = overrides.asyncStorage || { getItem: async () => null, setItem: async () => {} };
        return { __esModule: true, default: storageImpl, ...storageImpl };
      }
      return require(id);
    },
    careMod,
    carePath,
    path.dirname(carePath)
  );

  return {
    bridge: universalMod.exports,
    care: careMod.exports,
    scheduledStore,
    cancelCalls,
    scheduleCalls,
    channelCalls,
  };
}

describe('UniversalNotificationBridge Security, Quota, Race & Lifecycle Tests', () => {
  const baseNow = new Date(2026, 11, 5, 12, 0, 0, 0);
  const tPlus1h = baseNow.getTime() + 60 * 60 * 1000;

  function makeItem(id = 'item_1', extra = {}) {
    return {
      id,
      title: 'D Vitamini Hatırlatması',
      body: 'Günlük D vitamini damlası zamanı.',
      triggerEpochMs: tPlus1h,
      targetTab: 'home',
      ...extra,
    };
  }

  function makePayload(extra = {}) {
    return {
      groupTag: 'vitamin_d',
      channelKey: 'reminders',
      requiresVip: true,
      isVipActive: true,
      items: [makeItem('vit_1')],
      ...extra,
    };
  }

  it('1. Payload schema: rejects invalid groupTag, reserved tags, unknown fields, duplicate item ids, and >16KB payloads', async () => {
    const h = loadUniversalHarness();
    const invalidPayloads = [
      null,
      [],
      makePayload({ groupTag: '' }),
      makePayload({ groupTag: 'VitaminD' }),
      makePayload({ groupTag: '../escape' }),
      makePayload({ groupTag: 'a'.repeat(41) }),
      makePayload({ groupTag: 'care' }),
      makePayload({ groupTag: 'sweetspot' }),
      makePayload({ extraUnknownField: 'bad' }),
      makePayload({ items: [makeItem('a', { extraItemKey: true })] }),
      makePayload({ items: [makeItem('dup'), makeItem('dup')] }),
      makePayload({ items: [makeItem('bad id with spaces')] }),
      makePayload({ items: [makeItem('big', { body: 'x'.repeat(17000) })] }),
    ];

    for (const p of invalidPayloads) {
      const res = await h.bridge.syncUniversalNotificationGroup(p, baseNow);
      expect(res.ok).toBe(false);
      expect(res.action).toBe('rejected');
    }
    expect(h.scheduleCalls.length).toBe(0);
  });

  it('2. Text security: enforces NFC, code-point limits (80/240), rejects NUL/control chars, keeps HTML/JS as plain text', async () => {
    const h = loadUniversalHarness();

    // Sınır değerleri (80/240) kabul edilmeli, +1 reddedilmeli
    const okEmojiTitle = '🌙'.repeat(80);
    const okBody240 = 'a'.repeat(240);
    const okRes = await h.bridge.syncUniversalNotificationGroup(
      makePayload({
        items: [
          makeItem('ok_1', {
            title: okEmojiTitle,
            body: `${okBody240}`,
          }),
          makeItem('ok_2', {
            title: '<b>Bold</b>',
            body: '<script>alert(1)</script> güvenle düz metin',
          }),
        ],
      }),
      baseNow
    );
    expect(okRes.ok).toBe(true);
    expect(okRes.action).toBe('scheduled');
    expect(h.scheduledStore[1].content.body).toBe('<script>alert(1)</script> güvenle düz metin');

    const badTexts = [
      makeItem('t1', { title: '   ' }),
      makeItem('t2', { body: '' }),
      makeItem('t3', { title: 'a'.repeat(81) }),
      makeItem('t4', { body: 'a'.repeat(241) }),
      makeItem('t5', { title: 'Bad\u0000Nul' }),
      makeItem('t6', { body: 'Bad\u0007Bell' }),
      makeItem('t7', { title: 'Bad\tTab' }),
      makeItem('t8', { body: 'Bad\tTabBody' }),
    ];
    for (const badItem of badTexts) {
      const res = await h.bridge.syncUniversalNotificationGroup(
        makePayload({ groupTag: 'feeding_check', items: [badItem] }),
        baseNow
      );
      expect(res.ok).toBe(false);
      expect(res.action).toBe('rejected');
    }
  });

  it('3. Time boundaries: enforces [now+30s, now+30d] safe integers and rejects seconds/NaN/Infinity/floats', async () => {
    const h = loadUniversalHarness();
    const nowMs = baseNow.getTime();

    const invalidTimes = [
      nowMs + 29_999,
      nowMs + 30 * 24 * 60 * 60 * 1000 + 1,
      Math.floor(nowMs / 1000) + 3600, // saniye cinsinden değer
      NaN,
      Infinity,
      nowMs + 60_000.5, // float
      '2026-12-06T12:00:00Z',
    ];
    for (const badTs of invalidTimes) {
      const res = await h.bridge.syncUniversalNotificationGroup(
        makePayload({ items: [makeItem('tm', { triggerEpochMs: badTs })] }),
        baseNow
      );
      expect(res.ok).toBe(false);
      expect(res.action).toBe('rejected');
    }

    const okMin = await h.bridge.syncUniversalNotificationGroup(
      makePayload({
        groupTag: 'time_min',
        items: [makeItem('m1', { triggerEpochMs: nowMs + 30_000 })],
      }),
      baseNow
    );
    expect(okMin.ok).toBe(true);

    const okMax = await h.bridge.syncUniversalNotificationGroup(
      makePayload({
        groupTag: 'time_max',
        items: [makeItem('m2', { triggerEpochMs: nowMs + 30 * 24 * 60 * 60 * 1000 })],
      }),
      baseNow
    );
    expect(okMax.ok).toBe(true);
  });

  it('4. Platform fields: enforces Android 3-channel allowlist (skips on iOS) and strict targetTab allowlist', async () => {
    const hAnd = loadUniversalHarness({ platformOS: 'android' });
    const badChan = await hAnd.bridge.syncUniversalNotificationGroup(
      makePayload({ channelKey: 'custom_evil_channel' }),
      baseNow
    );
    expect(badChan.ok).toBe(false);
    expect(badChan.action).toBe('rejected');

    for (const badRoute of ['javascript:alert(1)', '../settings', 'https://evil.com', '<img src=x>', 'unknown_tab']) {
      const badRes = await hAnd.bridge.syncUniversalNotificationGroup(
        makePayload({ items: [makeItem('r1', { targetTab: badRoute })] }),
        baseNow
      );
      expect(badRes.ok).toBe(false);
      expect(badRes.action).toBe('rejected');
    }

    const okAnd = await hAnd.bridge.syncUniversalNotificationGroup(
      makePayload({ channelKey: 'gentle', items: [makeItem('r_ok', { targetTab: 'coach' })] }),
      baseNow
    );
    expect(okAnd.ok).toBe(true);
    expect(hAnd.channelCalls.length).toBe(1);
    expect(hAnd.channelCalls[0].channelId).toBe('mishil-universal-gentle');
    expect(hAnd.scheduledStore[0].content.channelId).toBe('mishil-universal-gentle');

    const hIos = loadUniversalHarness({ platformOS: 'ios' });
    const okIos = await hIos.bridge.syncUniversalNotificationGroup(
      makePayload({ channelKey: 'reminders', items: [makeItem('r_ios', { targetTab: 'timeline' })] }),
      baseNow
    );
    expect(okIos.ok).toBe(true);
    expect(hIos.channelCalls.length).toBe(0);
    expect(hIos.scheduledStore[0].content.channelId).toBeUndefined();
  });

  it('5. Quotas: enforces max 10/group, max 40 universal, and max 55 total alongside Care(14)+SweetSpot(1) without touching existing group', async () => {
    const h = loadUniversalHarness();

    // Grup içi 11 öğe -> reddedilmeli
    const eleven = Array.from({ length: 11 }, (_, i) => makeItem(`g_${i}`, { triggerEpochMs: tPlus1h + i * 60_000 }));
    const overGroup = await h.bridge.syncUniversalNotificationGroup(makePayload({ items: eleven }), baseNow);
    expect(overGroup.ok).toBe(false);
    expect(overGroup.action).toBe('rejected');

    // Care(14) + SweetSpot(1) + 4 diğer grup x 10 (40) = 55 tavan testi
    const care14 = Array.from({ length: 14 }, (_, i) => ({
      identifier: `care-${i}`,
      content: { data: { isMishilCareNotification: true } },
    }));
    const sweet1 = [{ identifier: 'sweet-1', content: { data: { isMishilSweetSpotNotification: true } } }];
    const hCap = loadUniversalHarness({ initialScheduled: [...care14, ...sweet1] });

    for (let g = 1; g <= 4; g++) {
      const items10 = Array.from({ length: 10 }, (_, i) =>
        makeItem(`i_${i}`, { triggerEpochMs: tPlus1h + (g * 10 + i) * 60_000 })
      );
      const res = await hCap.bridge.syncUniversalNotificationGroup(
        makePayload({ groupTag: `group_${g}`, items: items10 }),
        baseNow
      );
      expect(res.ok).toBe(true);
      expect(res.scheduledCount).toBe(10);
    }
    expect(hCap.scheduledStore.length).toBe(55);

    // 5. grup (+1) -> kota aşımı (40 evrensel ve 55 toplam), önceki gruplar korunmalı
    const resOver = await hCap.bridge.syncUniversalNotificationGroup(
      makePayload({ groupTag: 'group_5', items: [makeItem('extra_1')] }),
      baseNow
    );
    expect(resOver.ok).toBe(false);
    expect(resOver.action).toBe('rejected');
    expect(resOver.reason).toBe('quota_exceeded');
    expect(hCap.scheduledStore.length).toBe(55);
  });

  it('6. Idempotency: skips rescheduling when signature matches regardless of item order and updates when payload changes', async () => {
    const h = loadUniversalHarness();
    const itemA = makeItem('a', { triggerEpochMs: tPlus1h });
    const itemB = makeItem('b', { triggerEpochMs: tPlus1h + 120_000 });

    const r1 = await h.bridge.syncUniversalNotificationGroup(makePayload({ items: [itemA, itemB] }), baseNow);
    expect(r1.action).toBe('scheduled');
    expect(h.scheduleCalls.length).toBe(2);

    // Sıra ters olsa bile aynı imza -> unchanged
    const r2 = await h.bridge.syncUniversalNotificationGroup(makePayload({ items: [itemB, itemA] }), baseNow);
    expect(r2.ok).toBe(true);
    expect(r2.action).toBe('unchanged');
    expect(h.scheduleCalls.length).toBe(2);

    // Gövde değişirse güncellenmeli
    const r3 = await h.bridge.syncUniversalNotificationGroup(
      makePayload({ items: [makeItem('a', { body: 'Yeni metin', triggerEpochMs: tPlus1h }), itemB] }),
      baseNow
    );
    expect(r3.action).toBe('scheduled');
    expect(h.scheduledStore.length).toBe(2);
  });

  it('7. Concurrency races: serializes sync->cancel, cancel->sync, parallel groups A & B, and VIP cancel race', async () => {
    const h = loadUniversalHarness({
      onGetAll: async () => {
        await new Promise((r) => setTimeout(r, 10));
      },
    });

    // sync(A) -> hemen ardından cancel(A): sonda 0 kayıt kalmalı
    const [sRes, cRes] = await Promise.all([
      h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'race_a' }), baseNow),
      h.bridge.cancelUniversalNotificationGroup('race_a'),
    ]);
    expect(sRes.reason).toBe('superseded');
    expect(cRes.ok).toBe(true);
    expect(h.scheduledStore.length).toBe(0);

    // cancel(B) -> hemen ardından sync(B): sonda B kayıtları kalmalı
    const [c2Res, s2Res] = await Promise.all([
      h.bridge.cancelUniversalNotificationGroup('race_b'),
      h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'race_b' }), baseNow),
    ]);
    expect(c2Res.reason).toBe('superseded');
    expect(s2Res.action).toBe('scheduled');
    expect(h.scheduledStore.length).toBe(1);

    // Farklı iki grup paralel sync -> ikisi de sistemde kalmalı
    const [pA, pB] = await Promise.all([
      h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'para_one' }), baseNow),
      h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'para_two' }), baseNow),
    ]);
    expect(pA.action).toBe('scheduled');
    expect(pB.action).toBe('scheduled');
    expect(h.scheduledStore.length).toBe(3);

    // VIP sync devam ederken cancelAllCareNotifications -> VIP olan temizlenmeli, non-VIP korunmalı
    const [vipSync, nonVipSync, vipCancel] = await Promise.all([
      h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'vip_race', requiresVip: true }), baseNow),
      h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'free_race', requiresVip: false }), baseNow),
      h.care.cancelAllCareNotifications(),
    ]);
    expect(vipSync.reason).toBe('superseded');
    expect(nonVipSync.action).toBe('scheduled');
    expect(vipCancel).toBeUndefined();
    expect(h.scheduledStore.some((x) => x.content.data.groupTag === 'vip_race')).toBe(false);
    expect(h.scheduledStore.some((x) => x.content.data.groupTag === 'free_race')).toBe(true);
  });

  it('8. Partial failures: rolls back partial schedule errors and blocks duplicates on cancel_incomplete until retry succeeds', async () => {
    // 2. item schedule sırasında hata -> 1. item rollback edilmeli
    const hFailMid = loadUniversalHarness({ failOnScheduleNumber: 2 });
    const resMid = await hFailMid.bridge.syncUniversalNotificationGroup(
      makePayload({ items: [makeItem('one'), makeItem('two', { triggerEpochMs: tPlus1h + 60_000 })] }),
      baseNow
    );
    expect(resMid.ok).toBe(false);
    expect(resMid.reason).toBe('schedule_error');
    expect(hFailMid.scheduledStore.length).toBe(0);

    // Eski 2 bildirimli grup güncellenirken yeni 2. bildirim hata verirse eski grup geri yüklenmeli
    const futureRestore1 = Date.now() + 3600_000;
    const futureRestore2 = Date.now() + 7200_000;
    const hRestoreOld = loadUniversalHarness({
      failOnScheduleNumber: 2,
      initialScheduled: [
        {
          identifier: 'old-1',
          content: {
            title: 'Eski 1',
            body: 'Eski gövde 1',
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              itemId: 'old_1',
              groupSignature: 'old-sig',
            },
          },
          trigger: { type: 'date', date: new Date(futureRestore1) },
        },
        {
          identifier: 'old-2',
          content: {
            title: 'Eski 2',
            body: 'Eski gövde 2',
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              itemId: 'old_2',
              groupSignature: 'old-sig',
            },
          },
          trigger: { type: 'date', date: new Date(futureRestore2) },
        },
      ],
    });
    const resRestore = await hRestoreOld.bridge.syncUniversalNotificationGroup(
      makePayload({
        items: [
          makeItem('new_1', { triggerEpochMs: tPlus1h }),
          makeItem('new_2', { triggerEpochMs: tPlus1h + 60_000 }),
        ],
      }),
      baseNow
    );
    expect(resRestore.ok).toBe(false);
    expect(resRestore.reason).toBe('schedule_error');
    expect(hRestoreOld.scheduledStore.length).toBe(2);
    expect(hRestoreOld.scheduledStore.map((x) => x.content.data.itemId)).toEqual(['old_1', 'old_2']);

    // Kısmi iptal hatası -> cancel_incomplete ve yeni schedule yok; engel kalkınca retry başarıyla günceller
    const failIds = new Set(['stuck-id']);
    const hPartialCancel = loadUniversalHarness({
      failCancelIds: failIds,
      initialScheduled: [
        {
          identifier: 'stuck-id',
          content: {
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              groupSignature: 'old-sig',
            },
          },
        },
      ],
    });
    const resBlocked = await hPartialCancel.bridge.syncUniversalNotificationGroup(makePayload(), baseNow);
    expect(resBlocked.ok).toBe(false);
    expect(resBlocked.reason).toBe('cancel_incomplete');
    expect(hPartialCancel.scheduledStore.length).toBe(1);
    expect(hPartialCancel.scheduleCalls.length).toBe(0);

    // Retry sonrası başarı
    failIds.clear();
    const resRetry = await hPartialCancel.bridge.syncUniversalNotificationGroup(makePayload(), baseNow);
    expect(resRetry.ok).toBe(true);
    expect(resRetry.action).toBe('scheduled');
    expect(hPartialCancel.scheduledStore.length).toBe(1);
    expect(hPartialCancel.scheduledStore[0].identifier).not.toBe('stuck-id');

    // 2 kayıtlı grupta (ok-cancel + stuck-id) kısmi iptal -> ok-cancel geri yüklenir, 2 bildirim korunur
    const futurePartial1 = tPlus1h + 90_000;
    const futurePartial2 = tPlus1h + 180_000;
    const hPartialTwo = loadUniversalHarness({
      failCancelIds: new Set(['stuck-2']),
      initialScheduled: [
        {
          identifier: 'ok-cancel-1',
          content: {
            title: 'Eski 1',
            body: 'Beden 1',
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              itemId: 'old_cancel_1',
              groupSignature: 'old-sig',
            },
          },
          trigger: { type: 'date', date: new Date(futurePartial1) },
        },
        {
          identifier: 'stuck-2',
          content: {
            title: 'Eski 2',
            body: 'Beden 2',
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              itemId: 'old_stuck_2',
              groupSignature: 'old-sig',
            },
          },
          trigger: { type: 'date', date: new Date(futurePartial2) },
        },
      ],
    });
    const resPartialTwo = await hPartialTwo.bridge.syncUniversalNotificationGroup(makePayload(), baseNow);
    expect(resPartialTwo.ok).toBe(false);
    expect(resPartialTwo.reason).toBe('cancel_incomplete');
    expect(hPartialTwo.scheduledStore.length).toBe(2);
    expect(hPartialTwo.scheduledStore.map((x) => x.content.data.itemId)).toEqual(['old_stuck_2', 'old_cancel_1']);
  });

  it('9. Isolation: Care, SweetSpot, and non-VIP universal groups are isolated from targeted cancellations', async () => {
    const initial = [
      { identifier: 'care-1', content: { data: { isMishilCareNotification: true } } },
      { identifier: 'sweet-1', content: { data: { isMishilSweetSpotNotification: true } } },
    ];
    const h = loadUniversalHarness({ initialScheduled: initial });

    await h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'grp_vip', requiresVip: true }), baseNow);
    await h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'grp_free', requiresVip: false }), baseNow);
    expect(h.scheduledStore.length).toBe(4);

    // grp_vip iptali sadece grp_vip'i siler
    await h.bridge.cancelUniversalNotificationGroup('grp_vip');
    expect(h.scheduledStore.map((x) => x.identifier)).toContain('care-1');
    expect(h.scheduledStore.map((x) => x.identifier)).toContain('sweet-1');
    expect(h.scheduledStore.some((x) => x.content?.data?.groupTag === 'grp_free')).toBe(true);

    // Tekrar grp_vip ekleyip VIP bitişini simüle et: Care + SweetSpot + grp_vip silinir, grp_free kalır
    await h.bridge.syncUniversalNotificationGroup(makePayload({ groupTag: 'grp_vip', requiresVip: true }), baseNow);
    await h.care.cancelAllCareNotifications();
    expect(h.scheduledStore.length).toBe(1);
    expect(h.scheduledStore[0].content.data.groupTag).toBe('grp_free');
  });

  it('10. Permissions: permission_denied skips scheduling without wiping existing items', async () => {
    const hDenied = loadUniversalHarness({
      permStatus: 'denied',
      initialScheduled: [
        {
          identifier: 'existing-u-1',
          content: {
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              groupSignature: 'prev',
            },
          },
        },
      ],
    });
    const res = await hDenied.bridge.syncUniversalNotificationGroup(makePayload(), baseNow);
    expect(res.ok).toBe(false);
    expect(res.reason).toBe('permission_denied');
    expect(hDenied.scheduleCalls.length).toBe(0);
    expect(hDenied.scheduledStore.length).toBe(1);
  });

  it('11. Tap deduplication, safe route fallback & app.html JS SDK integration', () => {
    const h = loadUniversalHarness();
    const mockResp = {
      notification: {
        request: {
          identifier: 'tap-id-1',
          content: {
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              itemId: 'vit_1',
              targetTab: 'sounds',
            },
          },
        },
      },
    };
    const first = h.bridge.claimUniversalNotificationTap(mockResp);
    expect(first).toEqual({
      shouldHandle: true,
      dedupKey: 'tap-id-1',
      groupTag: 'vitamin_d',
      itemId: 'vit_1',
      targetTab: 'sounds',
    });

    const dup = h.bridge.claimUniversalNotificationTap(mockResp);
    expect(dup.shouldHandle).toBe(false);

    // Geçersiz/eskimiş rota güvenli varsayılana ('home') düşmeli
    const badRouteClaim = h.bridge.claimUniversalNotificationTap({
      notification: {
        request: {
          identifier: 'tap-id-bad',
          content: {
            data: {
              isMishilUniversalNotification: true,
              owner: 'universal',
              groupTag: 'vitamin_d',
              itemId: 'vit_2',
              targetTab: 'javascript:alert(1)',
            },
          },
        },
      },
    });
    expect(badRouteClaim.shouldHandle).toBe(true);
    expect(badRouteClaim.targetTab).toBe('home');

    const appHtmlSource = fs.readFileSync(path.resolve(__dirname, '../../public/app.html'), 'utf8');
    expect(appHtmlSource).toContain('universalNotifBridge: !!(window.MishilNative && window.MishilNative.universalNotifBridge)');
    expect(appHtmlSource).toContain('window.MishilNative.notifications = {');
    expect(appHtmlSource).toContain('LOCAL_NOTIF_SYNC_GROUP');
    expect(appHtmlSource).toContain('LOCAL_NOTIF_CANCEL_GROUP');

    const offlineHtmlSource = fs.readFileSync(
      path.resolve(__dirname, '../features/webview/offlineHtml.generated.ts'),
      'utf8'
    );
    expect(offlineHtmlSource).toContain('universalNotifBridge');
    expect(offlineHtmlSource).toContain('LOCAL_NOTIF_SYNC_GROUP');
  });
});
