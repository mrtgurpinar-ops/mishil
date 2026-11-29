// @ts-nocheck
const fs = require('fs');
const path = require('path');
const ts = require('typescript');

function loadCareNotificationEngine(overrides = {}) {
  const filePath = path.resolve(__dirname, '../features/notifications/careNotificationEngine.ts');
  const source = fs.readFileSync(filePath, 'utf8');
  const transpiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  });
  const mod = { exports: {} };
  const customRequire = (id) => {
    if (id === 'expo-notifications') return overrides.notifications || {};
    if (id === 'react-native') return { Platform: { OS: overrides.platformOS || 'ios' } };
    if (id === '@react-native-async-storage/async-storage') {
      const storageImpl = overrides.asyncStorage || { getItem: async () => null, setItem: async () => {} };
      return { __esModule: true, default: storageImpl, ...storageImpl };
    }
    return require(id);
  };
  const fn = new Function('exports', 'require', 'module', '__filename', '__dirname', transpiled.outputText);
  fn(mod.exports, customRequire, mod, filePath, path.dirname(filePath));
  return mod.exports;
}

const {
  buildCareNotificationPlan,
  DEFAULT_NOTIFICATION_SETTINGS,
  getVaccineMilestonesForCountry,
} = loadCareNotificationEngine();

describe('CareNotificationEngine Unit Tests', () => {
  const mockReferenceDate = new Date('2026-10-23T12:00:00.000Z');

  it('should generate routine sleep notifications within the 14-day window', () => {
    const baby = {
      babyName: 'Atlas',
      babyBdate: '2026-06-01',
    };

    const plan = buildCareNotificationPlan(baby, DEFAULT_NOTIFICATION_SETTINGS, mockReferenceDate, 14);

    expect(plan.length).toBeGreaterThan(0);
    expect(plan.length).toBeLessThanOrEqual(14); // iOS 64 limit protection
    expect(plan.every((item) => item.title.includes('Atlas'))).toBe(true);
  });

  it('should prioritize VACCINE notifications and prevent routine duplication on the same day', () => {
    // 2. ay aşısı = 60 gün. 3 gün önce bildirim = doğumdan 57 gün sonra.
    const birthDate = new Date(mockReferenceDate);
    birthDate.setDate(birthDate.getDate() - 57);
    const bdateStr = birthDate.toISOString().split('T')[0];

    const baby = {
      babyName: 'Defne',
      babyBdate: bdateStr,
    };

    const plan = buildCareNotificationPlan(baby, DEFAULT_NOTIFICATION_SETTINGS, mockReferenceDate, 14);

    const vaccineItems = plan.filter((item) => item.type === 'VACCINE');
    expect(vaccineItems.length).toBeGreaterThan(0);
    expect(vaccineItems[0].title).toContain('Aşı');

    // Aynı gün (YYYY-MM-DD) için tek bir bildirim olmalı (deduplication)
    const dates = plan.map((item) => item.date.toISOString().split('T')[0]);
    const uniqueDates = new Set(dates);
    expect(dates.length).toBe(uniqueDates.size);
  });

  it('should schedule LEAP week notification when baby is at milestone week', () => {
    // 4. Atak = 19. hafta (19 * 7 = 133 gün). Doğum tarihi 131 gün önce olursa 2 gün sonra atak başlar!
    const birthDate = new Date(mockReferenceDate);
    birthDate.setDate(birthDate.getDate() - 131);
    const bdateStr = birthDate.toISOString().split('T')[0];

    const baby = {
      babyName: 'Lina',
      babyBdate: bdateStr,
    };

    const plan = buildCareNotificationPlan(baby, DEFAULT_NOTIFICATION_SETTINGS, mockReferenceDate, 14);

    const leapItems = plan.filter((item) => item.type === 'LEAP');
    expect(leapItems.length).toBeGreaterThan(0);
    expect(leapItems[0].title).toContain('19. Hafta Büyüme Sıçraması');
  });

  it('should safely fallback to "Bebeğiniz" when baby name is empty or whitespace', () => {
    const baby = {
      babyName: '   ',
      babyBdate: '2026-05-10',
    };

    const plan = buildCareNotificationPlan(baby, DEFAULT_NOTIFICATION_SETTINGS, mockReferenceDate, 14);
    expect(plan.length).toBeGreaterThan(0);
    expect(plan[0].title).toContain('Bebeğiniz');
  });

  it('should gracefully handle future birth date (pregnancy mode) without crashing', () => {
    const futureDate = new Date(mockReferenceDate);
    futureDate.setDate(futureDate.getDate() + 30);

    const baby = {
      babyName: 'Umut',
      babyBdate: futureDate.toISOString().split('T')[0],
    };

    const plan = buildCareNotificationPlan(baby, DEFAULT_NOTIFICATION_SETTINGS, mockReferenceDate, 14);
    const vaccineOrLeap = plan.filter((item) => item.type === 'VACCINE' || item.type === 'LEAP');
    expect(vaccineOrLeap.length).toBe(0);
  });

  it('should return empty list when all notification settings are disabled', () => {
    const baby = {
      babyName: 'Eren',
      babyBdate: '2026-04-01',
    };

    const disabledSettings = {
      vaccineEnabled: false,
      routineSleepEnabled: false,
      leapWeeksEnabled: false,
      routineTime: '20:30',
    };

    const plan = buildCareNotificationPlan(baby, disabledSettings, mockReferenceDate, 14);
    expect(plan.length).toBe(0);
  });

  it('should generate English notifications and keep identical IDs when lang is en or en-US', () => {
    const birthDate = new Date(mockReferenceDate);
    birthDate.setDate(birthDate.getDate() - 57);
    const bdateStr = birthDate.toISOString().split('T')[0];

    const planTr = buildCareNotificationPlan(
      { babyName: 'Leo', babyBdate: bdateStr, lang: 'tr-TR' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );
    const planEn = buildCareNotificationPlan(
      { babyName: 'Leo', babyBdate: bdateStr, lang: 'en-US' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );

    expect(planEn.length).toBe(planTr.length);
    expect(planEn.map((i) => i.id)).toEqual(planTr.map((i) => i.id));
    const vaccineEn = planEn.find((i) => i.type === 'VACCINE');
    expect(vaccineEn?.title).toContain('Vaccine');
    const routineEn = planEn.find((i) => i.type === 'ROUTINE_SLEEP');
    expect(routineEn?.title).toContain('Is Leo sleeping peacefully?');
  });

  it('should fallback to "Your Baby" in English mode when babyName is empty or default Turkish placeholder', () => {
    const plan = buildCareNotificationPlan(
      { babyName: 'Bebeğim', babyBdate: '2026-05-10', lang: 'en' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );
    expect(plan.length).toBeGreaterThan(0);
    expect(plan[0].title).toContain('Your Baby');
  });

  it('should use country-specific vaccine milestones (UK 3rd month NHS vs DE 11th month STIKO vs TR)', () => {
    const ukMilestones = getVaccineMilestonesForCountry('GB');
    expect(ukMilestones.some((m) => m.month === 3)).toBe(true);
    expect(ukMilestones.some((m) => m.month === 1)).toBe(false);

    const deMilestones = getVaccineMilestonesForCountry('DE');
    expect(deMilestones.some((m) => m.month === 11)).toBe(true);

    const azMilestones = getVaccineMilestonesForCountry('AZ');
    expect(azMilestones.some((m) => m.month === 3)).toBe(true);

    // 3. ay (90 gün) aşısı için 3 gün önce bildirim = doğumdan 87 gün sonra (UK veya AZ protokolünde var, TR'de yok)
    const birthDate = new Date(mockReferenceDate);
    birthDate.setDate(birthDate.getDate() - 86);
    const bdateStr = birthDate.toISOString().split('T')[0];

    const planTr = buildCareNotificationPlan(
      { babyName: 'Mila', babyBdate: bdateStr, lang: 'tr', vaccineCountry: 'TR' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );
    const planGb = buildCareNotificationPlan(
      { babyName: 'Mila', babyBdate: bdateStr, lang: 'tr', vaccineCountry: 'GB' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );

    expect(planTr.some((i) => i.type === 'VACCINE' && i.id.includes('3m'))).toBe(false);
    const gbVac3m = planGb.find((i) => i.type === 'VACCINE' && i.id.includes('3m'));
    expect(gbVac3m).toBeDefined();
    // Yurt dışında yaşayan Türkçe kullanıcıda "aile sağlığı merkezi" yerine "çocuk doktorunuzdan veya kliniğinizden" yazmalı
    expect(gbVac3m?.body).toContain('çocuk doktorunuzdan veya kliniğinizden');
  });

  it('should rotate evening ROUTINE_SLEEP notifications with zero consecutive duplicates and adapt to baby age bracket', () => {
    // 1) Yenidoğan (45 günlük -> newborn_0_3m)
    const newbornPlan = buildCareNotificationPlan(
      { babyName: 'Mert', babyBdate: '2026-09-08', lang: 'tr' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );
    const routineNewborn = newbornPlan.filter((i) => i.type === 'ROUTINE_SLEEP');
    expect(routineNewborn.length).toBeGreaterThan(5);
    expect(routineNewborn[0].ageBracket).toBe('newborn_0_3m');

    // Ardışık hiçbir gün birebir aynı başlık ve gövde olmamalı
    for (let idx = 1; idx < routineNewborn.length; idx++) {
      expect(routineNewborn[idx].title).not.toBe(routineNewborn[idx - 1].title);
      expect(routineNewborn[idx].body).not.toBe(routineNewborn[idx - 1].body);
    }

    // 14 gün içinde en az 5 farklı bildirim başlığı kullanılmalı (bildirim yorgunluğu engeli)
    const uniqueTitles = new Set(routineNewborn.map((i) => i.title));
    expect(uniqueTitles.size).toBeGreaterThanOrEqual(5);

    // Yenidoğana özel "Anne Karnı Huzuru" (v03_newborn_4th_trimester_womb) varyantı yer almalı
    expect(routineNewborn.some((i) => i.title.includes('Anne Karnı Huzuru'))).toBe(true);

    // 2) 10 Aylık Bebek (toddler_9m_plus) -> Yenidoğan anne karnı varyantı yerine Kelt Arpı / Keçe Piyano gelmeli
    const olderPlan = buildCareNotificationPlan(
      { babyName: 'Zeynep', babyBdate: '2025-12-15', lang: 'tr' },
      DEFAULT_NOTIFICATION_SETTINGS,
      mockReferenceDate,
      14
    );
    const routineOlder = olderPlan.filter((i) => i.type === 'ROUTINE_SLEEP');
    expect(routineOlder[0].ageBracket).toBe('toddler_9m_plus');
    expect(routineOlder.some((i) => i.title.includes('Anne Karnı Huzuru'))).toBe(false);
    expect(routineOlder.some((i) => i.title.includes('Kelt Uyku Arpı') || i.title.includes('Keçe Piyano'))).toBe(true);
  });

  it('should suppress today evening notification when baby is already live sleeping (isLiveSleepingToday) and skip completed vaccine months', () => {
    const birthDate = new Date(mockReferenceDate);
    birthDate.setDate(birthDate.getDate() - 57); // 2. ay aşısına 3 gün var
    const bdateStr = birthDate.toISOString().split('T')[0];

    const planWithSuppression = buildCareNotificationPlan(
      {
        babyName: 'Kaan',
        babyBdate: bdateStr,
        lang: 'tr',
        isLiveSleepingToday: true,
        completedVaccineMonths: [2],
      },
      { ...DEFAULT_NOTIFICATION_SETTINGS, routineFrequency: 'smart_4d' },
      mockReferenceDate,
      14
    );

    // 1) Bugün (2026-10-23) bebek zaten canlı uykuda olduğu için bugünkü akşam bildirimi atlanmış olmalı
    expect(planWithSuppression.some((i) => i.id === 'routine-sleep-2026-10-23')).toBe(false);
    // 2) 2. ay aşısı tamamlandı olarak işaretlendiği için 2. ay aşı hatırlatması atlanmış olmalı
    expect(planWithSuppression.some((i) => i.type === 'VACCINE' && i.id.includes('2m'))).toBe(false);
    // 3) smart_4d modunda 14 günde maksimum 10 bildirim planlanmalı (her 3. gün dinlenme)
    expect(planWithSuppression.length).toBeLessThanOrEqual(10);
  });

  it('should configure foreground handler, Android high-importance channel, and deduplicate campaign push notifications', async () => {
    const store = new Map();
    const scheduledCalls = [];
    const channelCalls = [];
    let handlerConfig = null;

    const engineAndroid = loadCareNotificationEngine({
      platformOS: 'android',
      asyncStorage: {
        getItem: async (k) => (store.has(k) ? store.get(k) : null),
        setItem: async (k, v) => { store.set(k, v); },
      },
      notifications: {
        AndroidImportance: { MAX: 5, HIGH: 4 },
        AndroidNotificationVisibility: { PUBLIC: 1 },
        setNotificationHandler: (cfg) => { handlerConfig = cfg; },
        setNotificationChannelAsync: async (id, opts) => { channelCalls.push({ id, opts }); },
        getPermissionsAsync: async () => ({ status: 'granted' }),
        requestPermissionsAsync: async () => ({ status: 'granted' }),
        scheduleNotificationAsync: async (req) => { scheduledCalls.push(req); return 'notif_1'; },
      },
    });

    const res1 = await engineAndroid.triggerImmediateCampaignNotification({
      pulseId: 'pulse_test_77',
      title: '👑 Kurucu VIP Aile Hediyesi',
      body: '2 kişilik ortak aile takip hakkınız tanımlandı.',
      ctaAction: 'family_invite',
    });

    expect(res1.triggered).toBe(true);
    expect(handlerConfig).not.toBeNull();
    const fgBehavior = await handlerConfig.handleNotification();
    expect(fgBehavior.shouldShowBanner).toBe(true);
    expect(fgBehavior.shouldShowList).toBe(true);
    expect(fgBehavior.shouldPlaySound).toBe(true);
    expect(fgBehavior.shouldSetBadge).toBe(false);

    expect(channelCalls.length).toBe(1);
    expect(channelCalls[0].id).toBe('mishil-campaign-alerts');
    expect(channelCalls[0].opts.importance).toBe(5);

    expect(scheduledCalls.length).toBe(1);
    expect(scheduledCalls[0].trigger).toBeNull();
    expect(scheduledCalls[0].content.channelId).toBe('mishil-campaign-alerts');
    expect(scheduledCalls[0].content.data).toEqual({
      isMishilCampaignNotification: true,
      pulseId: 'pulse_test_77',
      ctaAction: 'family_invite',
    });

    // Aynı pulseId ile ikinci çağrı tekilleştirilmeli (already_triggered)
    const res2 = await engineAndroid.triggerImmediateCampaignNotification({
      pulseId: 'pulse_test_77',
      title: '👑 Kurucu VIP Aile Hediyesi',
      body: '2 kişilik ortak aile takip hakkınız tanımlandı.',
      ctaAction: 'family_invite',
    });
    expect(res2.triggered).toBe(false);
    expect(res2.reason).toBe('already_triggered');
    expect(scheduledCalls.length).toBe(1);

    // Eşzamanlı (concurrent) iki çağrı geldiğinde inFlightCampaignPushIds kilidi ikincisini await öncesinde elemeli
    const [conc1, conc2] = await Promise.all([
      engineAndroid.triggerImmediateCampaignNotification({
        pulseId: 'pulse_concurrent_99',
        title: 'Eşzamanlı Test',
        body: 'Gövde',
        ctaAction: 'dismiss_only',
      }),
      engineAndroid.triggerImmediateCampaignNotification({
        pulseId: 'pulse_concurrent_99',
        title: 'Eşzamanlı Test',
        body: 'Gövde',
        ctaAction: 'dismiss_only',
      }),
    ]);
    expect(conc1.triggered).toBe(true);
    expect(conc2.triggered).toBe(false);
    expect(conc2.reason).toBe('already_triggered');
    expect(scheduledCalls.length).toBe(2);
  });

  it('should deduplicate concurrent cold-start + listener notification taps and persist only upon CAMPAIGN_TAP_ACK', async () => {
    const store = new Map();
    let clearLastCalled = 0;
    const engineTap = loadCareNotificationEngine({
      platformOS: 'ios',
      asyncStorage: {
        getItem: async (k) => (store.has(k) ? store.get(k) : null),
        setItem: async (k, v) => { store.set(k, v); },
      },
      notifications: {
        clearLastNotificationResponseAsync: async () => { clearLastCalled += 1; },
      },
    });

    const mockResponse = {
      actionIdentifier: 'expo.modules.notifications.actions.DEFAULT',
      notification: {
        request: {
          identifier: 'notif_id_42',
          content: {
            data: {
              isMishilCampaignNotification: true,
              pulseId: 'pulse_tap_42',
              ctaAction: 'family_invite',
            },
          },
        },
      },
    };

    // Cold-start getLastNotificationResponseAsync ve listener aynı anda çağrıldığında yalnız biri shouldHandle=true dönmeli
    const [claimA, claimB] = await Promise.all([
      engineTap.claimCampaignNotificationTapIfUnhandled(mockResponse),
      engineTap.claimCampaignNotificationTapIfUnhandled(mockResponse),
    ]);
    expect(claimA.shouldHandle).toBe(true);
    expect(claimA.pulseId).toBe('pulse_tap_42');
    expect(claimA.ctaAction).toBe('family_invite');
    expect(claimB.shouldHandle).toBe(false);
    expect(claimB.reason).toBe('duplicate_in_memory');

    // WebView ACK gelmeden önce AsyncStorage'a henüz yazılmamış olmalı
    expect(store.has(`@mishil_campaign_tap_handled_${claimA.dedupKey}`)).toBe(false);

    // WebView CAMPAIGN_TAP_ACK gönderdiğinde kalıcı AsyncStorage ve clearLastNotificationResponseAsync çalışmalı
    await engineTap.markCampaignNotificationTapAcked(claimA.pulseId, claimA.dedupKey);
    expect(store.get(`@mishil_campaign_tap_handled_${claimA.dedupKey}`)).toBe('1');
    expect(clearLastCalled).toBe(1);

    // Uygulama yeniden başlatıldığında (bellek sıfırlansa bile) AsyncStorage'dan already_persisted dönmeli
    engineTap.__resetCampaignNotificationEngineForTests();
    const claimAfterRestart = await engineTap.claimCampaignNotificationTapIfUnhandled(mockResponse);
    expect(claimAfterRestart.shouldHandle).toBe(false);
    expect(claimAfterRestart.reason).toBe('already_persisted');
  });

  it('should not set Android channel on iOS and should handle permission_denied gracefully', async () => {
    const channelCallsIos = [];
    const scheduledCallsIos = [];
    const engineIosDenied = loadCareNotificationEngine({
      platformOS: 'ios',
      notifications: {
        setNotificationHandler: () => {},
        setNotificationChannelAsync: async (id) => { channelCallsIos.push(id); },
        getPermissionsAsync: async () => ({ status: 'denied' }),
        requestPermissionsAsync: async () => ({ status: 'denied' }),
        scheduleNotificationAsync: async (req) => { scheduledCallsIos.push(req); },
      },
    });

    const deniedRes = await engineIosDenied.triggerImmediateCampaignNotification({
      pulseId: 'pulse_ios_denied',
      title: 'Başlık',
      body: 'Mesaj',
    });
    expect(deniedRes.triggered).toBe(false);
    expect(deniedRes.reason).toBe('permission_denied');
    expect(channelCallsIos.length).toBe(0);
    expect(scheduledCallsIos.length).toBe(0);
  });
});
