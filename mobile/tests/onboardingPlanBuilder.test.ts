// @ts-nocheck
const fs = require('fs');
const path = require('path');
const vm = require('vm');

function createOnboardingEngineSandbox(initialStorage = {}) {
  const htmlPath = path.resolve(__dirname, '../../public/app.html');
  const html = fs.readFileSync(htmlPath, 'utf8').replace(/\r\n/g, '\n');

  const startMarker = '// === ONBOARDING COMBOBOX & PERSONAL PLAN BUILDER ENGINE (v4.49.0) ===';
  const endMarker = '// === END ONBOARDING COMBOBOX & PERSONAL PLAN BUILDER ENGINE (v4.49.0) ===';
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  if (startIdx === -1 || endIdx === -1) {
    throw new Error('Could not locate Onboarding Plan Builder Engine block in public/app.html');
  }
  const blockCode = html.slice(startIdx, endIdx + endMarker.length);

  const storage = new Map(Object.entries(initialStorage));
  const sandbox = {
    Date,
    Math,
    JSON,
    Number,
    String,
    Boolean,
    Array,
    Object,
    parseInt,
    parseFloat,
    isNaN,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
  };

  vm.runInNewContext(blockCode, sandbox, { filename: 'onboardingPlanBuilder.extracted.js' });
  return { sandbox, storage };
}

const SAMPLE_LEAPS = [
  { num: 1, startWeek: 4, endWeek: 5, stormWeek: 5, title: 'Değişen Duyular Dünyası', titleEn: 'World of Changing Sensations' },
  { num: 2, startWeek: 7, endWeek: 9, stormWeek: 8, title: 'Desenler ve Kalıplar Dünyası', titleEn: 'World of Patterns' },
  { num: 3, startWeek: 11, endWeek: 12, stormWeek: 12, title: 'Yumuşak Geçişler Dünyası', titleEn: 'World of Smooth Transitions' },
  { num: 4, startWeek: 15, endWeek: 19, stormWeek: 19, title: 'Olaylar Dünyası', titleEn: 'World of Events' },
];

const SAMPLE_TR_VACCINES = [
  { id: 'v_hepb_1', month: 0, name: 'Hepatit B (1. Doz)', nameEn: 'Hepatitis B (Dose 1)' },
  { id: 'v_hepb_2', month: 1, name: 'Hepatit B (2. Doz)', nameEn: 'Hepatitis B (Dose 2)' },
  { id: 'v_bcg', month: 2, name: 'BCG (Verem)', nameEn: 'BCG (Tuberculosis)' },
  { id: 'v_karma_1', month: 2, name: '5\'li Karma (1. Doz)', nameEn: 'DTaP-IPV-Hib (Dose 1)' },
  { id: 'v_karma_2', month: 4, name: '5\'li Karma (2. Doz)', nameEn: 'DTaP-IPV-Hib (Dose 2)' },
  { id: 'v_hepb_3', month: 6, name: 'Hepatit B (3. Doz)', nameEn: 'Hepatitis B (Dose 3)' },
];

describe('Onboarding Combobox & Personal Plan Builder Engine (v4.49.0)', () => {
  it('verifies mandatory single-entry Baby Name input (#onb-baby-name-input) on Step 1, Welcome Screen (#quiz-step-0) with honest trust pills, and zero duplicate post-paywall prompt', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');
    const onbStart = html.indexOf('<div id="screen-onboarding"');
    const mainStart = html.indexOf('<div class="screen-container no-scrollbar" id="main-app-screen">');
    expect(onbStart).toBeGreaterThan(-1);
    expect(mainStart).toBeGreaterThan(onbStart);

    const onboardingMarkup = html.slice(onbStart, mainStart);
    // Only #onb-baby-name-input is a text input inside #screen-onboarding (zero textareas)
    const textInputMatches = onboardingMarkup.match(/type="text"/g) || [];
    expect(textInputMatches.length).toBe(1);
    expect(onboardingMarkup.includes('id="onb-baby-name-input"')).toBe(true);
    expect(onboardingMarkup.includes('<textarea')).toBe(false);
    expect(onboardingMarkup.includes('id="quiz-step-0"')).toBe(true);
    expect(onboardingMarkup.includes('id="welcome-trust-pills"')).toBe(true);
    expect(onboardingMarkup.includes('id="btn-welcome-start-plan"')).toBe(true);
    expect(onboardingMarkup.includes('✨ 1 Dakikada Uyku Planımı Oluştur ➔')).toBe(true);
    // Welcome Screen must contain ZERO fake/static star ratings (AGENTS.md §6.1/§6.2)
    const step0Slice = onboardingMarkup.slice(onboardingMarkup.indexOf('id="quiz-step-0"'), onboardingMarkup.indexOf('id="quiz-step-1"'));
    expect(step0Slice.includes('★★★★★')).toBe(false);
    expect(step0Slice.includes('5.0')).toBe(false);
    expect(step0Slice.includes('nextQuizStep(1)')).toBe(true);
    expect(step0Slice.includes('openJoinFamilyModal()')).toBe(true);
    expect(step0Slice.includes('restoreVipRenewalPurchases()')).toBe(true);
    // currentQuizStep must be hoisted with var BEFORE checkOnboardingState() so top-level execution never hits TDZ ReferenceError
    const currentStepVarIdx = html.indexOf('var currentQuizStep = 0;');
    const checkOnbCallIdx = html.indexOf('checkOnboardingState();');
    expect(currentStepVarIdx).toBeGreaterThan(0);
    expect(checkOnbCallIdx).toBeGreaterThan(currentStepVarIdx);
    expect(html.includes('let currentQuizStep =')).toBe(false);
    // Step 1 mandatory name check & zero duplicate post-paywall prompt guarantee
    expect(html.includes('👶 Lütfen bebeğinizin adını girin')).toBe(true);
    expect(html.includes('function onOnboardingBabyNameInput(')).toBe(true);
    expect(html.includes("const nm = (!isPlaceholderBabyName(rawTypedName) ? rawTypedName : '') || fallbackKnownName;")).toBe(true);
    // Light theme contrast rules for #report-transformation-card, #quiz-back-btn, and .cancel-reason-chip
    expect(html.includes('[data-theme="light"] #report-transformation-card')).toBe(true);
    expect(html.includes('[data-theme="light"] #quiz-back-btn')).toBe(true);
    expect(html.includes('[data-theme="light"] .cancel-reason-chip')).toBe(true);
    const maybePostIdx = html.indexOf('function maybeOpenPostPaywallProfileModal()');
    const maybePostSlice = html.slice(maybePostIdx, maybePostIdx + 520);
    expect(maybePostSlice.includes('!isPlaceholderBabyName(existingSavedNm)')).toBe(true);
    expect(onboardingMarkup.includes('id="quiz-step-6"')).toBe(true);
    expect(onboardingMarkup.includes('id="quiz-step-7"')).toBe(true);
    expect(onboardingMarkup.includes('id="quiz-step-8"')).toBe(true);
    expect(onboardingMarkup.includes('id="report-personal-insights-card"')).toBe(true);
    expect(html.includes('id="modal-post-paywall-profile"')).toBe(true);

    // v4.58.0 Onboarding Card Order & Card 7 Option C (MışılSpot™ Calibration + 4 Quick Wake Chips):
    // 1:Profile -> 2:Sleep Challenge -> 3:Developmental Leaps -> 4:Vaccines -> 5:Feeding -> 6:Diaper -> 7:Sleep/MışılSpot Calibration -> 8:Report -> 9:Paywall
    const s1Idx = onboardingMarkup.indexOf('id="quiz-step-1"');
    const s2Idx = onboardingMarkup.indexOf('id="quiz-step-2"');
    const s3Idx = onboardingMarkup.indexOf('id="quiz-step-3"');
    const s4Idx = onboardingMarkup.indexOf('id="quiz-step-4"');
    const s5Idx = onboardingMarkup.indexOf('id="quiz-step-5"');
    const s6Idx = onboardingMarkup.indexOf('id="quiz-step-6"');
    const s7Idx = onboardingMarkup.indexOf('id="quiz-step-7"');
    const s8Idx = onboardingMarkup.indexOf('id="quiz-step-8"');
    expect(s1Idx).toBeLessThan(s2Idx);
    expect(s2Idx).toBeLessThan(s3Idx);
    expect(s3Idx).toBeLessThan(s4Idx);
    expect(s4Idx).toBeLessThan(s5Idx);
    expect(s5Idx).toBeLessThan(s6Idx);
    expect(s6Idx).toBeLessThan(s7Idx);
    expect(s7Idx).toBeLessThan(s8Idx);

    const step2Markup = onboardingMarkup.slice(s2Idx, s3Idx);
    const step3Markup = onboardingMarkup.slice(s3Idx, s4Idx);
    const step4Markup = onboardingMarkup.slice(s4Idx, s5Idx);
    const step5Markup = onboardingMarkup.slice(s5Idx, s6Idx);
    const step6Markup = onboardingMarkup.slice(s6Idx, s7Idx);
    const step7Markup = onboardingMarkup.slice(s7Idx, s8Idx);

    expect(step2Markup.includes('Uykuda şu an en büyük zorluğunuz nedir?')).toBe(true);
    expect(step2Markup.includes("selectQuizOption(this, 2, 'hard_settle')")).toBe(true);
    expect(step2Markup.includes('nextQuizStep(3)')).toBe(true);

    expect(step3Markup.includes('id="onb-leaps-checklist"')).toBe(true);
    expect(step3Markup.includes('saveOnboardingLeapsStep()')).toBe(true);

    expect(step4Markup.includes('id="onb-vaccines-checklist"')).toBe(true);
    expect(step4Markup.includes('saveOnboardingVaccinesStep()')).toBe(true);

    expect(step5Markup.includes('id="onb-feed-method-breast"')).toBe(true);
    expect(step5Markup.includes('saveOnboardingFeedStep(false)')).toBe(true);

    expect(step6Markup.includes('id="onb-diaper-kind-wet"')).toBe(true);
    expect(step6Markup.includes('saveOnboardingDiaperStep(false)')).toBe(true);

    expect(step7Markup.includes('🎯 SON ADIM • MIŞILSPOT™ KALİBRASYONU')).toBe(true);
    expect(step7Markup.includes('id="onb-sleep-quick-chips"')).toBe(true);
    expect(step7Markup.includes('applyQuickLastWakeMinsAgo(15, this)')).toBe(true);
    expect(step7Markup.includes('applyQuickLastWakeMinsAgo(60, this)')).toBe(true);
    expect(step7Markup.includes('applyQuickLastWakeMinsAgo(120, this)')).toBe(true);
    expect(step7Markup.includes('applyQuickLastWakeMinsAgo(180, this)')).toBe(true);
    expect(step7Markup.includes('📊 MışılSpot™ Raporumu Oluştur ➔')).toBe(true);
    expect(step7Markup.includes('Tam saati hatırlamıyorum, ortalama ile hesapla')).toBe(true);
  });

  it('clampBirthDateParts handles Gregorian leap years, 30-day months, and future date clamping', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 11, 14, 0, 0); // 11 Nov 2026

    // Leap year 2024 allows Feb 29
    const leap2024 = sandbox.clampBirthDateParts(2024, 2, 29, now);
    expect(leap2024.iso).toBe('2024-02-29');

    // Non-leap year 2025 clamps Feb 29 -> Feb 28
    const nonLeap2025 = sandbox.clampBirthDateParts(2025, 2, 29, now);
    expect(nonLeap2025.iso).toBe('2025-02-28');

    // April 31 -> April 30
    const apr30 = sandbox.clampBirthDateParts(2026, 4, 31, now);
    expect(apr30.iso).toBe('2026-04-30');

    // Future month/day in current year clamps to today (2026-11-11)
    const futureMonth = sandbox.clampBirthDateParts(2026, 12, 25, now);
    expect(futureMonth.iso).toBe('2026-11-11');
    const futureDay = sandbox.clampBirthDateParts(2026, 11, 28, now);
    expect(futureDay.iso).toBe('2026-11-11');
  });

  it('clampedAddMonths prevents month-end overflow (Jan 31 + 1 month -> Feb 28, never Mar 3)', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const jan31NonLeap = sandbox.clampedAddMonths('2026-01-31', 1);
    expect(jan31NonLeap.getFullYear()).toBe(2026);
    expect(jan31NonLeap.getMonth()).toBe(1); // Feb (0-indexed)
    expect(jan31NonLeap.getDate()).toBe(28);

    const jan31Leap = sandbox.clampedAddMonths('2024-01-31', 1);
    expect(jan31Leap.getFullYear()).toBe(2024);
    expect(jan31Leap.getMonth()).toBe(1);
    expect(jan31Leap.getDate()).toBe(29);
  });

  it('autoAdjustDayModeForHour and resolveRoutineEventTimestamp handle 00:30 night watch vs daytime clamp', () => {
    const { sandbox } = createOnboardingEngineSandbox();

    // Night shift at 00:30 selecting 23:00 auto-switches dayMode to yesterday
    const nightNow = new Date(2026, 10, 11, 0, 30, 0);
    expect(sandbox.autoAdjustDayModeForHour(23, 'today', nightNow)).toBe('yesterday');
    const nightTs = sandbox.resolveRoutineEventTimestamp('yesterday', 23, 15, nightNow);
    const nightDt = new Date(nightTs);
    expect(nightDt.getDate()).toBe(10);
    expect(nightDt.getHours()).toBe(23);
    expect(nightDt.getMinutes()).toBe(15);

    // Daytime at 14:20 selecting 15:00 on 'today' clamps to 14:20 today (never yesterday)
    const dayNow = new Date(2026, 10, 11, 14, 20, 0);
    expect(sandbox.autoAdjustDayModeForHour(15, 'today', dayNow)).toBe('today');
    const clampedTs = sandbox.resolveRoutineEventTimestamp('today', 15, 0, dayNow);
    const clampedDt = new Date(clampedTs);
    expect(clampedDt.getDate()).toBe(11);
    expect(clampedDt.getHours()).toBe(14);
    expect(clampedDt.getMinutes()).toBe(20);
  });

  it('getCumulativeLeapsForBaby applies premature correction for BabySteps™ and handles newborns (<4 weeks)', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 11, 12, 0, 0);

    // Born 10 weeks ago (70 days): chronological = Week 10 (Leaps 1 & 2 completed, Leap 3 upcoming)
    const tenWeeksAgo = '2026-09-02';
    const fullTerm = sandbox.getCumulativeLeapsForBaby(tenWeeksAgo, 0, SAMPLE_LEAPS, now);
    expect(fullTerm.chronoWeek).toBe(10);
    expect(fullTerm.effectiveWeek).toBe(10);
    expect(fullTerm.items.map((x) => `${x.leap.num}:${x.status}`)).toEqual([
      '1:completed',
      '2:completed',
      '3:upcoming',
    ]);

    // Same birth date, born 6 weeks premature -> effectiveWeek = 4 (Leap 1 active, Leap 2 not yet reached!)
    const premBaby = sandbox.getCumulativeLeapsForBaby(tenWeeksAgo, 6, SAMPLE_LEAPS, now);
    expect(premBaby.chronoWeek).toBe(10);
    expect(premBaby.effectiveWeek).toBe(4);
    expect(premBaby.items.map((x) => `${x.leap.num}:${x.status}`)).toEqual(['1:active']);

    // Newborn 10 days old -> includeNewbornSensory: true + Leap 1 upcoming
    const newborn = sandbox.getCumulativeLeapsForBaby('2026-11-01', 0, SAMPLE_LEAPS, now);
    expect(newborn.effectiveWeek).toBe(1);
    expect(newborn.includeNewbornSensory).toBe(true);
    expect(newborn.items[0].leap.num).toBe(1);
    expect(newborn.items[0].status).toBe('upcoming');
    expect(newborn.items[0].defaultChecked).toBe(false);
  });

  it('getCumulativeDueVaccinesForBirthDate uses chronological age (birth..today) and supports UK/schedule fallback', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 11, 12, 0, 0); // 11 Nov 2026

    // Baby born 3 months ago (11 Aug 2026) -> Month 0, Month 1, Month 2 vaccines are due; Month 4 is nextUpcoming
    const res3m = sandbox.getCumulativeDueVaccinesForBirthDate('2026-08-11', SAMPLE_TR_VACCINES, now);
    expect(res3m.isFallbackUpcoming).toBe(false);
    expect(res3m.dueVaccines.map((x) => x.vaccine.id)).toEqual([
      'v_hepb_1',
      'v_hepb_2',
      'v_bcg',
      'v_karma_1',
    ]);
    expect(res3m.nextUpcomingVaccine.id).toBe('v_karma_2');

    // Schedule starting at Month 2 (e.g. UK NHS) for a 2-week-old newborn -> fallback shows Month 2 first vaccines
    const ukStyleSchedule = [
      { id: 'uk_6in1_1', month: 2, name: '6-in-1 (Dose 1)' },
      { id: 'uk_rotavirus_1', month: 2, name: 'Rotavirus (Dose 1)' },
      { id: 'uk_6in1_2', month: 3, name: '6-in-1 (Dose 2)' },
    ];
    const ukNewborn = sandbox.getCumulativeDueVaccinesForBirthDate('2026-11-01', ukStyleSchedule, now);
    expect(ukNewborn.isFallbackUpcoming).toBe(true);
    expect(ukNewborn.dueVaccines.map((x) => x.vaccine.id)).toEqual(['uk_6in1_1', 'uk_rotavirus_1']);
  });

  it('upsertOnboardingRoutineEntry updates idempotently on Back/Next and deletes cleanly on Skip without touching user logs', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const userLog = { id: 'usr_999', type: 'feeding', timestamp: 1700000000000, title: 'Anne Sütü' };

    // Insert initial onboarding feeding entry
    let list = sandbox.upsertOnboardingRoutineEntry(
      [userLog],
      { type: 'feeding', timestamp: 1700003600000, title: 'Mama' },
      'onb_feed_init'
    );
    expect(list).toHaveLength(2);
    expect(list[0].id).toBe('onb_feed_init');
    expect(list[0].title).toBe('Mama');

    // User goes back and edits feeding method -> replaces onb_feed_init without duplicating
    list = sandbox.upsertOnboardingRoutineEntry(
      list,
      { type: 'feeding', timestamp: 1700005000000, title: 'Ek Gıda' },
      'onb_feed_init'
    );
    expect(list).toHaveLength(2);
    expect(list.filter((r) => r.id === 'onb_feed_init')).toHaveLength(1);
    expect(list[0].title).toBe('Ek Gıda');

    // User goes back and clicks "Skip" -> removes onb_feed_init while preserving userLog
    list = sandbox.upsertOnboardingRoutineEntry(list, null, 'onb_feed_init');
    expect(list).toHaveLength(1);
    expect(list[0].id).toBe('usr_999');
  });

  it('computePersonalReportInsights reflects real sleep, hunger overlap, observed leaps, and missing due vaccines', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 11, 14, 0, 0); // 14:00

    // 3-month-old baby (wake window 75m): woke at 13:15 -> next MışılSpot 14:30.
    // Last fed at 11:30 -> at 14:30 it will be 180 mins (>=150m), triggering Hunger × Sleep warning!
    // Missing 1 due vaccine (v_karma_1 unticked).
    const wakeTs = new Date(2026, 10, 11, 13, 15, 0).getTime();
    const feedTs = new Date(2026, 10, 11, 11, 30, 0).getTime();
    const diaperTs = new Date(2026, 10, 11, 13, 0, 0).getTime();

    const report = sandbox.computePersonalReportInsights({
      lang: 'tr',
      nowDate: now,
      bdate: '2026-08-11',
      prematureWeeks: 0,
      lastWakeTs: wakeTs,
      liveSleepStartIso: '',
      routines: [
        { id: 'onb_slp_init', type: 'sleep', endTs: wakeTs, timestamp: wakeTs, time: '13:15' },
        { id: 'onb_feed_init', type: 'feeding', timestamp: feedTs, time: '11:30', detail: 'Anne Sütü' },
        { id: 'onb_diaper_init', type: 'diaper', timestamp: diaperTs, time: '13:00', detail: 'Islak Bez' },
      ],
      checkedLeaps: { '1': true, '2': true },
      completedVaccines: {
        v_hepb_1: { done: true },
        v_hepb_2: { done: true },
        v_bcg: { done: true },
        // v_karma_1 intentionally left unticked!
      },
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
      manualLeap: null,
    });

    expect(report.wakeWindowMin).toBe(75);
    expect(report.sweetSpotTimeStr).toBe('14:30');
    expect(report.isLiveSleepingNow).toBe(false);
    expect(report.isOverdueNow).toBe(false);
    expect(report.sleepInsight).toContain('14:30');
    expect(report.feedingInsight).toContain('Açlık × Uyku Analizi');
    expect(report.feedingInsight).toContain('Son bez (13:00) işlendi');
    expect(report.leapsInsight).toContain('2/10');
    expect(report.vaccineInsight).toContain('3/4 Tamam');
    expect(report.vaccineInsight).toContain('1 aşı vakti geldi');
  });

  it('prevents DOM XSS via inline JS handlers or unescaped custom vaccine/routine payloads', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');
    // Checklist handlers must read data-* attributes rather than interpolating string literals into onclick
    expect(html.includes("toggleOnboardingVaccineItem('${")).toBe(false);
    expect(html.includes("toggleOnboardingLeapItem('${")).toBe(false);
    expect(html.includes("data-vac-id=\"${escapeHtml(v.id)}\"")).toBe(true);

    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 11, 14, 0, 0);
    const report = sandbox.computePersonalReportInsights({
      lang: 'tr',
      nowDate: now,
      bdate: '2026-08-11',
      routines: [
        {
          id: 'onb_feed_init',
          type: 'feeding',
          timestamp: now.getTime() - 30 * 60000,
          time: '13:30"><img src=x onerror=alert(1)>',
          detail: '<script>alert(2)</script>',
        },
      ],
      completedVaccines: {},
      schedule: [
        { id: "v_xss');alert(1)//", month: 0, name: '<svg onload=alert(3)>' },
      ],
      leapsList: SAMPLE_LEAPS,
    });

    expect(report.feedingInsight).not.toContain('<img');
    expect(report.feedingInsight).not.toContain('<script>');
    expect(report.feedingInsight).toContain('&lt;script&gt;');
    expect(report.vaccineInsight).not.toContain('<svg');
    expect(report.vaccineInsight).toContain('&lt;svg onload=alert(3)&gt;');
  });

  it('diffCalendarDays and getCumulativeLeapsForBaby use UTC calendar days without DST 23h/25h boundary drift', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    // Simulate a Date with a spring-forward +1h timezone offset change between March 1 and March 29 at 00:15 local time
    // Even at 00:15 on March 29, calendar days since March 1 MUST be exact 28 (Week 4 -> Leap 1 active)
    const march29EarlyMorning = new Date(2026, 2, 29, 0, 15, 0);
    expect(sandbox.diffCalendarDays('2026-03-01', march29EarlyMorning)).toBe(28);

    const leapAt4w = sandbox.getCumulativeLeapsForBaby('2026-03-01', 0, SAMPLE_LEAPS, march29EarlyMorning);
    expect(leapAt4w.chronoDays).toBe(28);
    expect(leapAt4w.effectiveWeek).toBe(4);
    expect(leapAt4w.items[0].leap.num).toBe(1);
    expect(leapAt4w.items[0].status).toBe('active');
  });

  it('promotes mishil_onb_live_sleep_draft across all onboarding completion flows so live sleep timer activates', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');
    const clearMatches = html.match(/localStorage\.removeItem\('mishil_onb_live_sleep_draft'\)/g) || [];
    // Cleared in clearOnboardingLiveSleepDraftIfAny, onPurchaseSuccess, activateTrialAndStart, skipOnboardingToApp, submitReviewerPin, restoreVipRenewalPurchases, and checkAndRestoreLiveSleep
    expect(clearMatches.length).toBeGreaterThanOrEqual(7);
  });

  it('splits Step 8 (Personal Report) and Step 9 (Focused Paywall) with Apple 3.1.2c annual price primacy and immediate skip', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');
    const step8Idx = html.indexOf('id="quiz-step-8"');
    const step9Idx = html.indexOf('id="quiz-step-9"');
    const mainIdx = html.indexOf('id="main-app-screen"');
    expect(step8Idx).toBeGreaterThan(-1);
    expect(step9Idx).toBeGreaterThan(step8Idx);
    expect(mainIdx).toBeGreaterThan(step9Idx);

    const step8Html = html.slice(step8Idx, step9Idx);
    const step9Html = html.slice(step9Idx, mainIdx);

    // Step 8 focuses strictly on personal report + visible transformation card + locked evening roadmap CTA, with zero plan cards
    expect(step8Html.includes('id="report-next-sweetspot-time"')).toBe(true);
    expect(step8Html.includes('id="report-transformation-card"')).toBe(true);
    expect(step8Html.includes('id="report-transformation-title"')).toBe(true);
    // Before/After transformation goals (#report-target-latency/wakes/extra & #report-score-val) must be ABOVE <details id="report-details-drawer"> (never hidden inside collapsed drawer!)
    const transIdx = step8Html.indexOf('id="report-transformation-card"');
    const latencyIdx = step8Html.indexOf('id="report-target-latency"');
    const drawerIdx = step8Html.indexOf('id="report-details-drawer"');
    expect(transIdx).toBeGreaterThan(-1);
    expect(latencyIdx).toBeGreaterThan(transIdx);
    expect(drawerIdx).toBeGreaterThan(latencyIdx);
    expect(step8Html.includes('id="report-locked-roadmap-card"')).toBe(true);
    expect(step8Html.includes('id="btn-report-unlock-plan"')).toBe(true);
    expect(step8Html.includes('id="onboarding-plan-monthly"')).toBe(false);

    // Step 9 contains Hard Paywall (zero skip button), dual 1st-month/month-2 pricing, Family Code, Apple 5.1.1v delete, legal links, and Reviewer PIN trigger
    expect(step9Html.includes('id="onboarding-plan-monthly"')).toBe(true);
    expect(step9Html.includes('id="onboarding-plan-yearly"')).toBe(true);
    expect(step9Html.includes('id="btn-onboarding-pro"')).toBe(true);
    expect(step9Html.includes('id="onboarding-skip-wrap"')).toBe(false);
    expect(step9Html.includes('openJoinFamilyModal()')).toBe(true);
    expect(step9Html.includes('id="onb-paywall-delete-btn"')).toBe(true);
    expect(step9Html.includes('id="paywall-version-trigger"')).toBe(true);
    // Concept D value anchoring on Step 9: zero daily-cost badge clutter (.badge-monthly-daily-cost) & zero front-facing '⚡ Tek Tuşla İptal' in micro trust strip
    expect(step9Html.includes('badge-monthly-daily-cost')).toBe(false);
    expect(step9Html.includes('⚡ Tek Tuşla İptal')).toBe(false);
    expect(step9Html.includes('Memnun kalırsanız ayda bir kahve fiyatına')).toBe(true);
    expect(step9Html.includes('class="paywall-micro-intro-pill"')).toBe(true);

    // Apple Guideline 3.1.2c: total annual billed amount (.price-yearly-text) must precede monthly equivalent (.price-yearly-monthly-eq-text)
    const yearlyCardStart = step9Html.indexOf('id="onboarding-plan-yearly"');
    const yearlySlice = step9Html.slice(yearlyCardStart, yearlyCardStart + 2200);
    expect(yearlySlice.indexOf('price-yearly-text')).toBeGreaterThan(-1);
    expect(yearlySlice.indexOf('price-yearly-monthly-eq-text')).toBeGreaterThan(yearlySlice.indexOf('price-yearly-text'));
  });

  it('computePersonalReportInsights distinguishes estimated vs logged wake and generates locked evening roadmap & tr/en/de chips', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 11, 14, 0, 0); // 14:00

    // Case 1: User skipped Step 2 (no wake log, not sleeping) -> honest isEstimatedWake: true
    const estReportEn = sandbox.computePersonalReportInsights({
      lang: 'en',
      nowDate: now,
      bdate: '2026-07-11', // 4 months -> wakeWindow 95m, bedtime 19:30 -> 19:••
      routines: [],
      checkedLeaps: {},
      completedVaccines: {},
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });
    expect(estReportEn.isEstimatedWake).toBe(true);
    expect(estReportEn.hasLoggedWake).toBe(false);
    expect(estReportEn.wakeSourceLine).toContain('initial estimate');
    expect(estReportEn.nextNapLockedMask).toMatch(/^\d{2}:••$/);
    expect(estReportEn.idealBedtimeMask).toBe('19:••');
    expect(estReportEn.chips.feedChip).toContain('Feeding');
    expect(estReportEn.chips.vaccineChip).toContain('Due');

    // Case 2: Logged wake in German -> hasLoggedWake: true, isEstimatedWake: false
    const wakeTs = new Date(2026, 10, 11, 13, 0, 0).getTime();
    const loggedDe = sandbox.computePersonalReportInsights({
      lang: 'de',
      nowDate: now,
      bdate: '2026-07-11',
      lastWakeTs: wakeTs,
      routines: [{ id: 'onb_slp_init', type: 'sleep', endTs: wakeTs, timestamp: wakeTs, time: '13:00' }],
      checkedLeaps: { '1': true },
      completedVaccines: {
        v_hepb_1: { done: true },
        v_hepb_2: { done: true },
        v_bcg: { done: true },
        v_karma_1: { done: true },
        v_karma_2: { done: true },
      },
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });
    expect(loggedDe.hasLoggedWake).toBe(true);
    expect(loggedDe.isEstimatedWake).toBe(false);
    expect(loggedDe.sweetSpotTimeStr).toBe('14:45');
    expect(loggedDe.nextNapLockedMask).toBe('17:••');
    expect(loggedDe.chips.vaccineChip).toBe('💉 Impfpass aktuell ✓');
  });

  it('enforces v4.55.0 Hard Paywall & paid 1st-month intro architecture without free trial or freemium bypasses', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');
    expect(html.includes('var SOFT_VIP_DURATION_MS = 0;')).toBe(true);
    expect(html.includes('var FREE_SOUND_PREVIEW_TOTAL_MS = 0;')).toBe(true);
    expect(html.includes('return !isSubscriptionCurrentlyActive();')).toBe(true);
    expect(html.includes('chk-medical-disclaimer')).toBe(false);
    expect(html.includes('toggleDisclaimerConsent')).toBe(false);

    // Multi-surface paywall compliance on #vip-renewal-modal as well
    const modalIdx = html.indexOf('id="vip-renewal-modal"');
    expect(modalIdx).toBeGreaterThan(0);
    const modalChunk = html.slice(modalIdx, modalIdx + 12000);
    expect(modalChunk.indexOf('price-yearly-text')).toBeGreaterThan(0);
    expect(modalChunk.indexOf('price-yearly-text')).toBeLessThan(modalChunk.indexOf('price-yearly-monthly-eq-text'));
    expect(modalChunk.includes('id="vip-renewal-timeline-day7-text"')).toBe(true);
    expect(modalChunk.includes('/terms')).toBe(true);
    expect(modalChunk.includes('/privacy')).toBe(true);
    expect(modalChunk.includes('handleReviewerTap()')).toBe(true);

    // Cross-language Back navigation (Step 9 -> Step 8) & Native Build 68 post-paywall naming sync
    expect(html.includes('generateSleepReport({ preservePlan: true, silentHaptic: true })')).toBe(true);
    expect(html.includes('window.__mishilWasExitingOnboarding')).toBe(true);
    expect(html.includes('openVipRenewalModal(lastVipRenewalFeature, { silentRefresh: true })')).toBe(true);
  });

  it('v4.50.2: aligns overdue MışılSpot displayTimeStr to current clock, labels Yesterday/Today, advances locked 2nd nap, and honors sleepStepSkipped', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    // Reproduce user test screenshot: 5-month-old baby (wakeWindow 105m), woke Yesterday at 13:25, evaluated Today at 07:36
    const now = new Date(2026, 10, 12, 7, 36, 0); // 12 Nov 2026 07:36
    const wakeYesterdayTs = new Date(2026, 10, 11, 13, 25, 0).getTime(); // 11 Nov 2026 13:25

    const overdueTr = sandbox.computePersonalReportInsights({
      lang: 'tr',
      nowDate: now,
      bdate: '2026-06-20',
      lastWakeTs: wakeYesterdayTs,
      routines: [
        { id: 'onb_slp_init', type: 'sleep', endTs: wakeYesterdayTs, timestamp: wakeYesterdayTs, time: '13:25' },
      ],
      checkedLeaps: {},
      completedVaccines: {},
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });

    expect(overdueTr.wakeWindowMin).toBe(105);
    expect(overdueTr.isOverdueNow).toBe(true);
    // Raw target stays HH:MM ('15:10'), while displayTimeStr aligns to current clock ('07:36')
    expect(overdueTr.sweetSpotTimeStr).toBe('15:10');
    expect(overdueTr.displayTimeStr).toBe('07:36');
    expect(overdueTr.wakeSourceLine).toContain('Dün 13:25');
    expect(overdueTr.wakeSourceLine).toContain('Hedef (Dün 15:10) geçti');
    expect(overdueTr.sleepInsight).toContain('16 sa 26 dk');
    // 2nd nap advances from max(now=07:36, nextSpot=yesterday 15:10) + (45 + 105)m = 10:06 -> '10:••'
    expect(overdueTr.nextNapLockedMask).toBe('10:••');

    // Same scenario when user explicitly clicked "Skip for now" on Step 2 -> ignores stale sleep logs
    const skippedTr = sandbox.computePersonalReportInsights({
      lang: 'tr',
      nowDate: now,
      bdate: '2026-06-20',
      sleepStepSkipped: true,
      lastWakeTs: wakeYesterdayTs,
      routines: [
        { id: 'old_slp_99', type: 'sleep', endTs: wakeYesterdayTs, timestamp: wakeYesterdayTs, time: '13:25' },
      ],
      checkedLeaps: {},
      completedVaccines: {},
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });
    expect(skippedTr.isOverdueNow).toBe(false);
    expect(skippedTr.isEstimatedWake).toBe(true);
    expect(skippedTr.displayTimeStr).toBe('09:21');
  });

  it('v4.50.2: storage.ts merges device quotas monotonically in SecureStore and preserves them across clearPersonalAppData', async () => {
    const ts = require('typescript');
    const storagePath = path.resolve(__dirname, '../lib/storage.ts');
    const source = fs.readFileSync(storagePath, 'utf8');
    const transpiled = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
    });

    const secureMap = new Map();
    const asyncMap = new Map([
      ['@mishil_baby_profile', '{"babyName":"Mina"}'],
      ['@mishil_onboarding_completed', 'true'],
      ['mishil_active_baby_id', 'b1'],
    ]);

    const mod = { exports: {} };
    const customRequire = (id) => {
      if (id === 'react-native') return { Platform: { OS: 'ios' } };
      if (id === 'expo-secure-store') {
        return {
          getItemAsync: async (k) => {
            await new Promise((r) => setTimeout(r, 5));
            return secureMap.has(k) ? secureMap.get(k) : null;
          },
          setItemAsync: async (k, v) => {
            await new Promise((r) => setTimeout(r, 5));
            secureMap.set(k, String(v));
          },
          deleteItemAsync: async (k) => { secureMap.delete(k); },
        };
      }
      if (id === '@react-native-async-storage/async-storage') {
        return {
          getItem: async (k) => (asyncMap.has(k) ? asyncMap.get(k) : null),
          setItem: async (k, v) => { asyncMap.set(k, String(v)); },
          removeItem: async (k) => { asyncMap.delete(k); },
          multiRemove: async (keys) => { keys.forEach((k) => asyncMap.delete(k)); },
        };
      }
      return require(id);
    };
    const fn = new Function('exports', 'require', 'module', '__filename', '__dirname', transpiled.outputText);
    fn(mod.exports, customRequire, mod, storagePath, path.dirname(storagePath));
    const { storage, DEVICE_QUOTAS_KEY } = mod.exports;

    await storage.setToken('jwt_secret_123');
    await storage.mergeDeviceQuotas({ onboardedOnce: true, firstSpotUsed: true, freeSoundElapsedMs: 24500 });
    // Attempting to downgrade booleans or elapsed ms must be ignored monotonically
    const merged = await storage.mergeDeviceQuotas({ onboardedOnce: false, firstSpotUsed: false, freeSoundElapsedMs: 5000, freeDadiUsed: true });
    expect(merged.onboardedOnce).toBe(true);
    expect(merged.firstSpotUsed).toBe(true);
    expect(merged.freeDadiUsed).toBe(true);
    expect(merged.freeSoundElapsedMs).toBe(24500);

    // Account deletion wipes personal profile/token in SecureStore & AsyncStorage while preserving anonymous device quotas
    await storage.clearPersonalAppData();
    expect(await storage.getToken()).toBeNull();
    expect(asyncMap.has('@mishil_baby_profile')).toBe(false);
    expect(asyncMap.has('@mishil_onboarding_completed')).toBe(false);
    expect(secureMap.has(DEVICE_QUOTAS_KEY)).toBe(true);

    const postDeleteQuotas = await storage.getDeviceQuotas();
    expect(postDeleteQuotas.onboardedOnce).toBe(true);
    expect(postDeleteQuotas.firstSpotUsed).toBe(true);
    expect(postDeleteQuotas.freeDadiUsed).toBe(true);
    expect(postDeleteQuotas.freeSoundElapsedMs).toBe(24500);

    // Concurrent calls must serialize cleanly via deviceQuotaMutex without overwriting each other
    await Promise.all([
      storage.mergeDeviceQuotas({ freeCryUsed: true }),
      storage.mergeDeviceQuotas({ freeSoundElapsedMs: 58900 }),
      storage.mergeDeviceQuotas({ freeSoundElapsedMs: 12000 }),
    ]);
    const afterConcurrent = await storage.getDeviceQuotas();
    expect(afterConcurrent.freeCryUsed).toBe(true);
    expect(afterConcurrent.freeDadiUsed).toBe(true);
    expect(afterConcurrent.freeSoundElapsedMs).toBe(58900);
  });

  it('v4.50.2+: enforces Hard Paywall zero free sound preview, Spotlight zero-drift, full-width drawer, and repeat-onboarding shield', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');

    // Full-width stacked drawer + Spotlight zero-drift hooks
    expect(html.includes('body.spotlight-tour-open .tab-view.active')).toBe(true);
    expect(html.includes('function updateSpotlightGeometry(')).toBe(true);
    expect(html.includes('target.scrollIntoView({ behavior: \'smooth\'')).toBe(false);

    // v4.55.0: Free sound preview retired (0ms) — sounds require active VIP subscription
    expect(html.includes('var FREE_SOUND_PREVIEW_TOTAL_MS = 0;')).toBe(true);

    // Repeat-onboarding & Keychain personal-data clear bridge hooks
    expect(html.includes("openVipRenewalModal('restart_quiz')")).toBe(true);
    expect(html.includes('if (!isSubscriptionCurrentlyActive() && isRepeatDeviceOnboarding())')).toBe(true);
    expect(html.includes('if (prev === 8 && !isSubscriptionCurrentlyActive() && isRepeatDeviceOnboarding())')).toBe(true);
    expect(html.includes("type: 'CLEAR_PERSONAL_DATA'")).toBe(true);
    expect(html.includes("type: 'SYNC_DEVICE_QUOTAS'")).toBe(true);
  });

  it('v4.51.1: handles >24h "Yesterday" (Dün 06:45 at 07:34 = 1489m) without discarding wake log and surfaces Şimdi/Now/Jetzt hero', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const now = new Date(2026, 10, 13, 7, 34, 0); // 13 Nov 2026 07:34
    const wakeYesterdayMorningTs = new Date(2026, 10, 12, 6, 45, 0).getTime(); // 12 Nov 2026 06:45 (1489 mins ago)

    const trRes = sandbox.computePersonalReportInsights({
      lang: 'tr',
      nowDate: now,
      bdate: '2026-06-20',
      lastWakeTs: wakeYesterdayMorningTs,
      routines: [
        { id: 'onb_slp_init', type: 'sleep', endTs: wakeYesterdayMorningTs, timestamp: wakeYesterdayMorningTs, time: '06:45' },
      ],
      checkedLeaps: {},
      completedVaccines: {},
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });

    expect(trRes.isEstimatedWake).toBe(false);
    expect(trRes.hasLoggedWake).toBe(true);
    expect(trRes.isOverdueNow).toBe(true);
    expect(trRes.heroDisplayStr).toBe('Şimdi');
    expect(trRes.wakeSourceLine).toContain('Dün 06:45');
    expect(trRes.wakeSourceLine).toContain('24 sa 49 dk önce');
    expect(trRes.wakeSourceLine).toContain('Hedef (Dün 08:30) geçti');

    const enRes = sandbox.computePersonalReportInsights({
      lang: 'en',
      nowDate: now,
      bdate: '2026-06-20',
      lastWakeTs: wakeYesterdayMorningTs,
      routines: [
        { id: 'onb_slp_init', type: 'sleep', endTs: wakeYesterdayMorningTs, timestamp: wakeYesterdayMorningTs, time: '06:45' },
      ],
      checkedLeaps: {},
      completedVaccines: {},
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });
    expect(enRes.heroDisplayStr).toBe('Now');
    expect(enRes.wakeSourceLine).toContain('Yesterday 06:45');
    expect(enRes.wakeSourceLine).toContain('24h 49m ago');

    const deRes = sandbox.computePersonalReportInsights({
      lang: 'de',
      nowDate: now,
      bdate: '2026-06-20',
      lastWakeTs: wakeYesterdayMorningTs,
      routines: [
        { id: 'onb_slp_init', type: 'sleep', endTs: wakeYesterdayMorningTs, timestamp: wakeYesterdayMorningTs, time: '06:45' },
      ],
      checkedLeaps: {},
      completedVaccines: {},
      schedule: SAMPLE_TR_VACCINES,
      leapsList: SAMPLE_LEAPS,
    });
    expect(deRes.heroDisplayStr).toBe('Jetzt');
    expect(deRes.wakeSourceLine).toContain('Gestern 06:45 Uhr');
  });

  it('v4.51.1: preserves onboarding routines (onb_slp_init/feed/diaper) in skipOnboardingToApp and supports multi-day date & active-day average', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');

    // 1. skipOnboardingToApp is strictly blocked under Hard Paywall and never wipes onboarding logs
    const skipIdx = html.indexOf('function skipOnboardingToApp(');
    expect(skipIdx).toBeGreaterThan(0);
    const skipSlice = html.slice(skipIdx, skipIdx + 350);
    expect(skipSlice.includes('openOnboardingPaywallStep()')).toBe(true);
    expect(skipSlice.includes("r.id !== 'onb_slp_init'")).toBe(false);
    expect(skipSlice.includes("removeItem('mishil_onboarding_last_wake_ts')")).toBe(false);

    // 2. activeRoutines hoisted safely with var (no late let activeRoutines TDZ)
    expect(html.includes('var activeRoutines = [];')).toBe(true);
    expect(html.includes('let activeRoutines = JSON.parse')).toBe(false);

    // 3. Routine modal date picker + Analytics day-grouping & activeDaysCount average
    expect(html.includes('id="routine-modal-date"')).toBe(true);
    expect(html.includes('function resolveSleepTimestamps(startStr, endStr, referenceTs, referenceStartTs, explicitDateStr, nowRef)')).toBe(true);
    expect(html.includes('function formatRoutineGroupDayHeader(')).toBe(true);
    expect(html.includes('const activeDaysCount = buckets.filter(b => b.mins > 0).length;')).toBe(true);
    expect(html.includes('totalMins / (activeDaysCount * 60)')).toBe(true);
  });

  it('v4.51.1: resolveSleepTimestamps & resolveModalEventDate preserve exact HH:MM user inputs and anchor selected date to sleep start day', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8').replace(/\r\n/g, '\n');

    const isoFnStart = html.indexOf('function getLocalDateIsoString(dtObj)');
    const isoFnEnd = html.indexOf('function formatShortMonthDay(');
    expect(isoFnStart).toBeGreaterThan(0);
    expect(isoFnEnd).toBeGreaterThan(isoFnStart);

    const sliceStart = html.indexOf('function formatTimeHHMM(d)');
    const sliceEnd = html.indexOf('function shiftModalSleepTime(');
    expect(sliceStart).toBeGreaterThan(0);
    expect(sliceEnd).toBeGreaterThan(sliceStart);

    sandbox.window = sandbox;
    sandbox.document = { getElementById: () => null };
    sandbox.hapticSelection = () => {};
    sandbox.activeRoutines = [];
    vm.runInNewContext(
      html.slice(isoFnStart, isoFnEnd) + '\n' + html.slice(sliceStart, sliceEnd),
      sandbox,
      { filename: 'routineDateHelpers.extracted.js' }
    );

    const now = new Date(2026, 10, 13, 14, 20, 35); // 13 Nov 2026 14:20:35

    // 1. Explicit "Bugün" (2026-11-13) with future time (13:00 -> 15:00):
    // Never mutates user's HH:MM (13:00 -> 15:00, 120 mins); shifts calendar day to 2026-11-12
    const futureEndNap = sandbox.resolveSleepTimestamps('13:00', '15:00', null, null, '2026-11-13', now);
    expect(sandbox.getLocalDateIsoString(futureEndNap.startDate)).toBe('2026-11-12');
    expect(sandbox.getLocalDateIsoString(futureEndNap.endDate)).toBe('2026-11-12');
    expect(sandbox.formatTimeHHMM(futureEndNap.startDate)).toBe('13:00');
    expect(sandbox.formatTimeHHMM(futureEndNap.endDate)).toBe('15:00');
    expect(futureEndNap.durMins).toBe(120);

    // 2. Explicit "Bugün" with both start & end in the future (15:00 -> 16:00):
    // Preserves exact 15:00 -> 16:00 (60m) on yesterday (2026-11-12) without mutating HH:MM
    const bothFuture = sandbox.resolveSleepTimestamps('15:00', '16:00', null, null, '2026-11-13', now);
    expect(sandbox.getLocalDateIsoString(bothFuture.startDate)).toBe('2026-11-12');
    expect(sandbox.getLocalDateIsoString(bothFuture.endDate)).toBe('2026-11-12');
    expect(sandbox.formatTimeHHMM(bothFuture.startDate)).toBe('15:00');
    expect(sandbox.formatTimeHHMM(bothFuture.endDate)).toBe('16:00');
    expect(bothFuture.durMins).toBe(60);

    // 3. Explicit "Dün" (2026-11-12) overnight sleep (22:30 -> 06:45):
    // Anchors selected "Dün" (2026-11-12) to sleep start (22:30) and wakes up today (2026-11-13 06:45, 495 mins)
    const yesterdayOvernight = sandbox.resolveSleepTimestamps('22:30', '06:45', null, null, '2026-11-12', now);
    expect(sandbox.getLocalDateIsoString(yesterdayOvernight.startDate)).toBe('2026-11-12');
    expect(sandbox.getLocalDateIsoString(yesterdayOvernight.endDate)).toBe('2026-11-13');
    expect(sandbox.formatTimeHHMM(yesterdayOvernight.startDate)).toBe('22:30');
    expect(sandbox.formatTimeHHMM(yesterdayOvernight.endDate)).toBe('06:45');
    expect(yesterdayOvernight.durMins).toBe(495);

    // 4. Feed/Diaper/Custom resolveModalEventDate parity on explicit "Bugün" vs "Dün" (never mutates HH:MM)
    const futureFeed = sandbox.resolveModalEventDate('2026-11-13', '16:30', null, now);
    expect(sandbox.getLocalDateIsoString(futureFeed)).toBe('2026-11-12');
    expect(sandbox.formatTimeHHMM(futureFeed)).toBe('16:30');

    const yesterdayFeed = sandbox.resolveModalEventDate('2026-11-12', '18:45', null, now);
    expect(sandbox.getLocalDateIsoString(yesterdayFeed)).toBe('2026-11-12');
    expect(sandbox.formatTimeHHMM(yesterdayFeed)).toBe('18:45');
  });

  it('v4.51.2: recomputeDailyNapIndices numbers daytime naps strictly per calendar day in chronological order and resets each morning', () => {
    const { sandbox } = createOnboardingEngineSandbox();
    const routines = [
      // Onboarding initial wake entry (must never get numbered as Daytime Nap #1)
      {
        id: 'onb_slp_init',
        type: 'sleep',
        sleepKind: 'onb_nap',
        title: 'Son Uyku',
        timestamp: new Date(2026, 10, 13, 8, 0, 0).getTime(),
        endTs: new Date(2026, 10, 13, 8, 0, 0).getTime(),
      },
      // Yesterday (2026-11-13) naps with stale inflated indices from older builds
      {
        id: 'slp_yest_2',
        type: 'sleep',
        sleepKind: 'nap',
        napIndex: 8,
        start: '14:00',
        end: '15:10',
        startTs: new Date(2026, 10, 13, 14, 0, 0).getTime(),
        endTs: new Date(2026, 10, 13, 15, 10, 0).getTime(),
        timestamp: new Date(2026, 10, 13, 15, 10, 0).getTime(),
        durationMins: 70,
      },
      {
        id: 'slp_yest_1',
        type: 'sleep',
        sleepKind: 'nap',
        napIndex: 7,
        start: '09:30',
        end: '10:30',
        startTs: new Date(2026, 10, 13, 9, 30, 0).getTime(),
        endTs: new Date(2026, 10, 13, 10, 30, 0).getTime(),
        timestamp: new Date(2026, 10, 13, 10, 30, 0).getTime(),
        durationMins: 60,
      },
      // Overnight night sleep (2026-11-13 21:00 -> 2026-11-14 06:45) — must NOT increment today's nap counter
      {
        id: 'slp_night',
        type: 'sleep',
        sleepKind: 'night',
        napIndex: 9,
        start: '21:00',
        end: '06:45',
        startTs: new Date(2026, 10, 13, 21, 0, 0).getTime(),
        endTs: new Date(2026, 10, 14, 6, 45, 0).getTime(),
        timestamp: new Date(2026, 10, 14, 6, 45, 0).getTime(),
        durationMins: 585,
      },
      // Today (2026-11-14) afternoon nap logged BEFORE morning nap
      {
        id: 'slp_today_afternoon',
        type: 'sleep',
        sleepKind: 'nap',
        start: '13:30',
        end: '14:40',
        startTs: new Date(2026, 10, 14, 13, 30, 0).getTime(),
        endTs: new Date(2026, 10, 14, 14, 40, 0).getTime(),
        timestamp: new Date(2026, 10, 14, 14, 40, 0).getTime(),
        durationMins: 70,
      },
      // Today (2026-11-14) morning nap logged retroactively
      {
        id: 'slp_today_morning',
        type: 'sleep',
        sleepKind: 'nap',
        start: '09:45',
        end: '10:35',
        startTs: new Date(2026, 10, 14, 9, 45, 0).getTime(),
        endTs: new Date(2026, 10, 14, 10, 35, 0).getTime(),
        timestamp: new Date(2026, 10, 14, 10, 35, 0).getTime(),
        durationMins: 50,
      },
    ];

    sandbox.recomputeDailyNapIndices(routines, 'tr');

    const byId = Object.fromEntries(routines.map((r) => [r.id, r]));
    expect(byId.onb_slp_init.napIndex).toBeUndefined();
    expect(byId.slp_yest_1.napIndex).toBe(1);
    expect(byId.slp_yest_2.napIndex).toBe(2);
    expect(byId.slp_night.sleepKind).toBe('night');
    expect(byId.slp_night.napIndex).toBeUndefined();
    expect(byId.slp_night.title).toBe('Gece Uykusu');

    // Today starts fresh at #1 in chronological order!
    expect(byId.slp_today_morning.napIndex).toBe(1);
    expect(byId.slp_today_morning.title).toBe('1. Gündüz Uykusu (Nap 1)');
    expect(byId.slp_today_afternoon.napIndex).toBe(2);
    expect(byId.slp_today_afternoon.title).toBe('2. Gündüz Uykusu (Nap 2)');

    // Localization parity across EN / DE
    expect(sandbox.resolveLocalizedRoutineCopy(byId.slp_today_morning, 'en').title).toBe('Daytime Nap #1');
    expect(sandbox.resolveLocalizedRoutineCopy(byId.slp_today_afternoon, 'de').title).toBe('2. Tagschlaf (Nickerchen 2)');

    // Deleting today's morning nap shifts afternoon nap down to #1
    const afterDelete = routines.filter((r) => r.id !== 'slp_today_morning');
    sandbox.recomputeDailyNapIndices(afterDelete, 'tr');
    expect(byId.slp_today_afternoon.napIndex).toBe(1);
    expect(byId.slp_today_afternoon.title).toBe('1. Gündüz Uykusu (Nap 1)');
  });

  it('v4.51.2: 6-step full-app Spotlight tour covers Home, Center Sleep FAB, Analytics, Coach & Sounds for new users only without Settings card', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8').replace(/\r\n/g, '\n');

    // Settings view no longer contains manual Spotlight Tour card
    const settingsStart = html.indexOf('<div id="view-settings"');
    const settingsEnd = html.indexOf('<!-- HUCKLEBERRY / NAPPER BENCHMARK: 6 ADIMLI', settingsStart);
    expect(settingsStart).toBeGreaterThan(0);
    expect(settingsEnd).toBeGreaterThan(settingsStart);
    const settingsMarkup = html.slice(settingsStart, settingsEnd);
    expect(settingsMarkup.includes('startSpotlightTour(')).toBe(false);

    // Extract getSpotlightSteps and verify 6 full-app targets across TR / EN / DE
    const fnStart = html.indexOf('function getSpotlightSteps()');
    const fnEnd = html.indexOf('var spotlightTrackingRafId = null;', fnStart);
    expect(fnStart).toBeGreaterThan(0);
    expect(fnEnd).toBeGreaterThan(fnStart);

    let activeLang = 'tr';
    const tourCtx = {
      getBaby: () => ({ name: 'Atlas' }),
      getDefaultBabyName: () => 'Bebeğiniz',
      isDe: () => activeLang === 'de',
      isEn: () => activeLang === 'en',
    };
    vm.runInNewContext(html.slice(fnStart, fnEnd), tourCtx);

    for (const lang of ['tr', 'en', 'de']) {
      activeLang = lang;
      const steps = tourCtx.getSpotlightSteps();
      expect(steps.length).toBe(6);
      expect(steps.map((s) => s.selector)).toEqual([
        '#home-organic-hero',
        '.quick-bento-grid',
        '#dock-center-fab',
        '#view-analytics .analytics-organic-card',
        '#view-coach .chat-bubble-dadi',
        '#sounds-timer-card',
      ]);
      expect(steps.map((s) => s.tab)).toEqual(['home', 'home', 'home', 'analytics', 'coach', 'sounds']);
      expect(steps[2].isDockTarget).toBe(true);
    }

    // Verify every tour selector exists in app.html DOM and Freemium preview guard exists
    expect(html.includes('id="dock-center-fab"')).toBe(true);
    expect(html.includes('id="sounds-timer-card"')).toBe(true);
    expect(html.includes('switchTab(targetTab, { fromSpotlightTour: true })')).toBe(true);
    expect(html.includes("localStorage.getItem('mishil_spotlight_tour_done') === 'true'")).toBe(true);
  });

  it('v4.51.3: Spatial Dual-Focus Spotlight tour provides navPath breadcrumbs, persistent dock beacons, sub-tab union cutouts, header callouts & interactive dock tap progression', () => {
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8').replace(/\r\n/g, '\n');

    // Verify persistent dock z-index, multi-hole SVG mask, location pill & dock/header beacons exist in DOM/CSS
    expect(html.includes('body.spotlight-tour-open .tab-bar')).toBe(true);
    expect(html.includes('id="spotlight-scrim-svg"')).toBe(true);
    expect(html.includes('id="spotlight-mask-main"')).toBe(true);
    expect(html.includes('id="spotlight-mask-header"')).toBe(true);
    expect(html.includes('id="spotlight-mask-dock"')).toBe(true);
    expect(html.includes('id="spotlight-location-pill"')).toBe(true);
    expect(html.includes('id="spotlight-dock-beacon"')).toBe(true);
    expect(html.includes('id="home-header-actions"')).toBe(true);
    expect(html.includes('id="home-quick-tools-header"')).toBe(true);
    expect(html.includes('id="coach-cry-solver-bar"')).toBe(true);
    expect(html.includes('id="sounds-settings-btn"')).toBe(true);

    const fnStart = html.indexOf('function getSpotlightSteps()');
    const fnEnd = html.indexOf('var spotlightTrackingRafId = null;', fnStart);
    let activeLang = 'tr';
    const tourCtx = {
      getBaby: () => ({ name: 'Atlas' }),
      getDefaultBabyName: () => 'Bebeğiniz',
      isDe: () => activeLang === 'de',
      isEn: () => activeLang === 'en',
    };
    vm.runInNewContext(html.slice(fnStart, fnEnd), tourCtx);

    for (const lang of ['tr', 'en', 'de']) {
      activeLang = lang;
      const steps = tourCtx.getSpotlightSteps();
      expect(steps.length).toBe(6);
      steps.forEach((st) => {
        expect(typeof st.navPath).toBe('string');
        expect(st.navPath.startsWith('📍')).toBe(true);
        expect(typeof st.dockHint).toBe('string');
        expect(st.dockHint.length).toBeGreaterThan(5);
      });
      expect(steps[0].includeSelector).toBe('#view-home .segmented-control');
      expect(steps[0].headerSelector).toBe('#home-header-actions');
      expect(steps[1].includeSelector).toBe('#home-quick-tools-header');
      expect(steps[3].includeSelector).toBe('#view-analytics .analytics-segment-row');
      expect(steps[4].includeSelector).toBe('#coach-cry-solver-bar');
      expect(steps[5].includeSelector).toBe('#view-sounds .cat-chips-row');
      expect(steps[5].headerSelector).toBe('#sounds-settings-btn');
    }

    // Verify resolveSpotlightTargetUnionRect & handleSpotlightDockTap behavior in VM
    const unionStart = html.indexOf('function resolveSpotlightTargetUnionRect(');
    const unionEnd = html.indexOf('function setSvgMaskRectAttrs(', unionStart);
    const tapStart = html.indexOf('function handleSpotlightDockTap(');
    const tapEnd = html.indexOf('window.handleSpotlightDockTap = handleSpotlightDockTap;', tapStart);
    expect(unionStart).toBeGreaterThan(0);
    expect(tapStart).toBeGreaterThan(0);

    let nextCalled = 0;
    let renderCalled = 0;
    const dockVm = {
      spotlightStepIndex: 0,
      getSpotlightSteps: () => {
        activeLang = 'tr';
        return tourCtx.getSpotlightSteps();
      },
      nextSpotlightStep: () => { nextCalled++; dockVm.spotlightStepIndex++; },
      renderSpotlightStep: () => { renderCalled++; },
      hapticPulse: () => {},
      document: {
        body: { classList: { contains: (c) => c === 'spotlight-tour-open' } },
        getElementById: (id) => (id === 'spotlight-tour-overlay' ? { classList: { contains: (c) => c === 'active' } } : null),
        querySelector: (sel) => (sel === '#seg' ? { getBoundingClientRect: () => ({ left: 16, top: 64, right: 359, bottom: 104, width: 343, height: 40 }) } : null),
      },
    };
    vm.runInNewContext(
      html.slice(unionStart, unionEnd) + '\n' + html.slice(tapStart, tapEnd),
      dockVm
    );

    const unionRect = dockVm.resolveSpotlightTargetUnionRect(
      { getBoundingClientRect: () => ({ left: 16, top: 114, right: 359, bottom: 300, width: 343, height: 186 }) },
      { includeSelector: '#seg' }
    );
    expect(unionRect.top).toBe(64);
    expect(unionRect.bottom).toBe(300);
    expect(unionRect.height).toBe(236);

    // Tapping non-current tab ('analytics') jumps directly to Step 4 (index 3)
    let stopped = false;
    dockVm.handleSpotlightDockTap({
      target: { closest: () => ({ id: '', getAttribute: () => 'analytics' }) },
      preventDefault: () => {},
      stopPropagation: () => { stopped = true; },
      stopImmediatePropagation: () => {},
    });
    expect(stopped).toBe(true);
    expect(dockVm.spotlightStepIndex).toBe(3);
    expect(renderCalled).toBe(1);

    // Tapping currently focused tab ('analytics' on index 3) advances to next step
    dockVm.handleSpotlightDockTap({
      target: { closest: () => ({ id: '', getAttribute: () => 'analytics' }) },
      preventDefault: () => {},
      stopPropagation: () => {},
      stopImmediatePropagation: () => {},
    });
    expect(nextCalled).toBe(1);
    expect(dockVm.spotlightStepIndex).toBe(4);
  });

  it('v4.55.0: enforces 3-state First-Month Intro Eligibility (Apple 3.1.2c), Hard Paywall lock & live care session protection', () => {
    const ts = require('typescript');
    const htmlPath = path.resolve(__dirname, '../../public/app.html');
    const html = fs.readFileSync(htmlPath, 'utf8');
    const scriptCode = html.slice(html.indexOf('<script>') + 8, html.lastIndexOf('</script>'));

    function extractBlock(src, marker) {
      const idx = src.indexOf(marker);
      if (idx === -1) throw new Error('Marker not found: ' + marker);
      let depth = 0;
      let started = false;
      for (let i = idx; i < src.length; i++) {
        if (src[i] === '{') { depth++; started = true; }
        else if (src[i] === '}') {
          depth--;
          if (started && depth === 0) return src.slice(idx, i + 1);
        }
      }
      throw new Error('Unclosed block: ' + marker);
    }

    // Full inline <script> syntax verification (guards against any unbalanced brace anywhere in app.html)
    expect(() => new vm.Script(scriptCode, { filename: 'app.html' })).not.toThrow();
    expect(scriptCode).toContain('function enforceHardPaywallIfNeeded()');
    expect(scriptCode).toContain("const REVIEWER_PINS = ['MISIL-REV-9842'];");
    // Spotlight Tour Hard Paywall guard (Claude task-859 #1: tour must never launch over active paywall or for unsubscribed user)
    const startTourBlock = extractBlock(scriptCode, 'function startSpotlightTour(');
    expect(startTourBlock).toContain('!isSubscriptionCurrentlyActive()');
    expect(startTourBlock).toContain("getElementById('vip-renewal-modal')");
    const switchTabBlock = extractBlock(scriptCode, 'function switchTab(');
    expect(switchTabBlock).not.toContain('!fromTour && tabName === \'analytics\'');
    expect(switchTabBlock).not.toContain('!fromTour && !canAccessCoachTab()');

    const currMapStart = scriptCode.indexOf('const CURRENCY_CODE_MAP = {');
    const currMapEnd = scriptCode.indexOf('};', currMapStart) + 2;
    const introMapStart = scriptCode.indexOf('const INTRO_FIRST_MONTH_PPP_BY_CURRENCY = {');
    const baseMapStart = scriptCode.indexOf('const BASE_MONTHLY_PPP_BY_CURRENCY = {', introMapStart);
    const baseMapEnd = scriptCode.indexOf('};', baseMapStart) + 2;
    const pricingSnippet = [
      'var activeLang = "tr";',
      'function isEn() { return activeLang === "en"; }',
      'function isDe() { return activeLang === "de"; }',
      'function trEnDe(tr, en, de) { return activeLang === "de" ? de : (activeLang === "en" ? en : tr); }',
      scriptCode.slice(currMapStart, currMapEnd),
      scriptCode.slice(introMapStart, baseMapEnd),
      extractBlock(scriptCode, 'function parseNumericPrice('),
      extractBlock(scriptCode, 'function resolveCurrencySymbolFromStore('),
      extractBlock(scriptCode, 'function hasLocalPriorSubscriptionOrTrialTrace('),
      extractBlock(scriptCode, 'function hasPositiveStoreIntroOffer('),
      extractBlock(scriptCode, 'function hasZeroStoreFreeTrialOffer('),
      extractBlock(scriptCode, 'function resolveMonthlyIntroEligibility('),
      extractBlock(scriptCode, 'function formatLocalizedPriceDisplay('),
      extractBlock(scriptCode, 'function getDynamicPricingState('),
      extractBlock(scriptCode, 'function buildPaywallCtaLabel('),
      extractBlock(scriptCode, 'function buildPaywallShieldLabel('),
      extractBlock(scriptCode, 'function buildPaywallLegalTimelineLabel('),
      extractBlock(scriptCode, 'function hasActiveInProgressCareSession('),
      extractBlock(scriptCode, 'window.applyStorePrices = function('),
    ].join('\n');

    const store = {};
    const domNodes = {
      '.price-monthly-text': [{ textContent: '' }],
      '.price-monthly-strike-text': [{ textContent: '', style: {} }],
      '.price-monthly-primary-text': [{ textContent: '₺149,99' }],
      '.price-monthly-unit-text': [{ textContent: '/ay' }],
      '.price-monthly-after-text': [{ textContent: '', innerHTML: '', style: {} }],
      '.price-monthly-subtext': [{ id: 'onb-sub', textContent: '' }],
      '.price-yearly-text': [{ textContent: '' }],
      '.price-yearly-monthly-eq-text': [{ textContent: '' }],
      '.price-yearly-subtext, #plan-yearly-subtext, #settings-plan-sub-yearly': [{ id: 'plan-yearly-subtext', textContent: '' }],
      '.price-daily-diaper-subtext': [{ textContent: '' }],
      '.price-daily-subtext': [{ textContent: '' }],
      '.price-yearly-discount-badge, #plan-yearly-discount-badge, #settings-plan-badge-yearly': [{ id: 'plan-yearly-discount-badge', textContent: '' }],
      '.badge-trial-7d-hero': [{ textContent: '' }],
      '.badge-trial-7d-vip': [{ textContent: '' }],
      '.badge-trial-7d-flex, .badge-trial-7d': [{ id: 'onb-badge', textContent: '', style: {} }],
      '.paywall-micro-intro-pill': [{ textContent: '' }],
    };
    const vmCtx = {
      window: { __MISHIL_STORE_PRICES__: {}, __MISHIL_SUB_META__: null },
      document: {
        querySelectorAll: (sel) => domNodes[sel] || [],
        getElementById: () => null,
      },
      localStorage: {
        getItem: (k) => (k in store ? store[k] : null),
        setItem: (k, v) => { store[k] = String(v); },
        removeItem: (k) => { delete store[k]; },
      },
      isPaidOrVerifiedVip: () => false,
      escapeHtml: (s) => String(s),
      isPurchaseInFlight: false,
      isSleeping: false,
      isNursing: false,
      liveNursingState: null,
      Intl,
      Number,
      String,
      Math,
      JSON,
    };
    vm.runInNewContext(
      pricingSnippet + '\nthis._p = { dp: getDynamicPricingState, apply: window.applyStorePrices, cta: buildPaywallCtaLabel, shield: buildPaywallShieldLabel, legal: buildPaywallLegalTimelineLabel, care: hasActiveInProgressCareSession, setLang: (l) => { activeLang = l; } };',
      vmCtx
    );

    // State 1 (Group A): Store-verified eligible new subscriber -> ₺49,99 (%67 indirim) 1st month + ₺149,99/ay renewal
    const dpEligible = vmCtx._p.dp({
      monthly: '₺149,99',
      monthlyPrice: 149.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺49,99',
      introMonthlyPrice: 49.99,
      introEligibility: 'eligible',
      introOfferType: 'paid_intro',
    });
    expect(dpEligible.showIntroOffer).toBe(true);
    expect(dpEligible.isStoreVerifiedIntro).toBe(true);
    expect(dpEligible.isFreeTrialIntro).toBe(false);
    expect(dpEligible.introMonthlyStr).toBe('₺49,99');
    expect(dpEligible.monthlyStr).toBe('₺149,99');
    expect(vmCtx._p.cta('monthly', dpEligible)).toBe('✨ İlk Ay %67 İndirimle (₺49,99) VIP Başlat');
    expect(vmCtx._p.shield('monthly', dpEligible)).toBe('☕ İlk ay tanışmamıza özel ₺49,99 • Memnun kalırsanız ayda bir kahve fiyatına devam edebilirsiniz');
    expect(vmCtx._p.shield('yearly', dpEligible)).toBe('👑 Yıllık ₺599,99 • Tüm yıl %67 indirim avantajı & 3 cihazda ortak kullanım');
    expect(vmCtx._p.legal('monthly', dpEligible)).toContain('2. aydan itibaren Aylık ₺149,99/ay');

    // State 1-Free (Group B): Store-verified eligible FREE_TRIAL subscriber -> ₺0 1st month + ₺149,99/ay renewal
    const dpFreeTrial = vmCtx._p.dp({
      monthly: '₺149,99',
      monthlyPrice: 149.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺0',
      introMonthlyPrice: 0,
      introEligibility: 'eligible',
      introOfferType: 'free_trial',
    });
    expect(dpFreeTrial.showIntroOffer).toBe(true);
    expect(dpFreeTrial.isStoreVerifiedIntro).toBe(true);
    expect(dpFreeTrial.isFreeTrialIntro).toBe(true);
    expect(dpFreeTrial.introMonthlyStr).toBe('₺0');
    expect(vmCtx._p.cta('monthly', dpFreeTrial)).toBe('🎁 İlk Ay Ücretsiz VIP Başlat');
    expect(vmCtx._p.shield('monthly', dpFreeTrial)).toBe('🛡️ Bugün tanışmamıza özel ücretsiz • Memnun kalırsanız ayda bir kahve fiyatına devam edebilirsiniz');
    expect(vmCtx._p.legal('monthly', dpFreeTrial)).toContain('İlk 1 ay ücretsizdir');

    // State 2a: Store reports 'ineligible' (returning/former trial user) -> ZERO ₺49,99 claim, shows ₺149,99/ay directly
    const dpIneligible = vmCtx._p.dp({
      monthly: '₺149,99',
      monthlyPrice: 149.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺49,99',
      introMonthlyPrice: 49.99,
      introEligibility: 'ineligible',
    });
    expect(dpIneligible.showIntroOffer).toBe(false);
    expect(vmCtx._p.cta('monthly', dpIneligible)).toBe('🌙 Aylık VIP Başlat (₺149,99/ay)');
    expect(vmCtx._p.cta('monthly', dpIneligible)).not.toContain('₺49,99');
    expect(vmCtx._p.shield('monthly', dpIneligible)).toBe('☕ Ayda bir kahve fiyatına (₺149,99/ay) • Tüm VIP özellikler anında açılır');

    // State 2b: Legacy client ('unknown') WITH local prior subscription trace -> treated as 'ineligible'
    store.mishil_has_ever_subscribed = '1';
    const dpLocalPrior = vmCtx._p.dp({ monthly: '₺149,99', monthlyPrice: 149.99, yearly: '₺599,99', yearlyPrice: 599.99, currencyCode: 'TRY' });
    expect(dpLocalPrior.introEligibility).toBe('ineligible');
    expect(dpLocalPrior.showIntroOffer).toBe(false);
    delete store.mishil_has_ever_subscribed;

    // State 2c: Old app-only 'mishil_trial_start' (without real store subscription) must NOT falsely block new user eligibility
    store.mishil_trial_start = '2026-10-01T00:00:00.000Z';
    const dpTrialRemnant = vmCtx._p.dp({ monthly: '₺149,99', monthlyPrice: 149.99, yearly: '₺599,99', yearlyPrice: 599.99, currencyCode: 'TRY' });
    expect(dpTrialRemnant.introEligibility).toBe('unknown_new_user');
    expect(dpTrialRemnant.isConditionalUnknownIntro).toBe(true);
    delete store.mishil_trial_start;

    // State 1b: Android Build 71 defaultOption price collision (prod.price === 49.99 === introMonthlyPrice) recovers base ₺149,99
    const dpAndroidCollision = vmCtx._p.dp({
      monthly: '₺49,99',
      monthlyPrice: 49.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺49,99',
      introMonthlyPrice: 49.99,
      introEligibility: 'eligible',
    });
    expect(dpAndroidCollision.isStoreVerifiedIntro).toBe(true);
    expect(dpAndroidCollision.introMonthlyStr).toBe('₺49,99');
    expect(dpAndroidCollision.monthlyVal).toBe(149.99);
    expect(dpAndroidCollision.monthlyStr).toBe('₺149,99');

    // Rendered DOM verification across Group A (paid_intro), Group B (free_trial), and Ineligible states via applyStorePrices
    vmCtx._p.apply({
      monthly: '₺149,99',
      monthlyPrice: 149.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺49,99',
      introMonthlyPrice: 49.99,
      introEligibility: 'eligible',
      introOfferType: 'paid_intro',
    });
    expect(domNodes['.badge-trial-7d-hero'][0].textContent).toBe('🔥 İLK AY %67 İNDİRİM • ₺49,99');
    expect(domNodes['.badge-trial-7d-flex, .badge-trial-7d'][0].textContent).toBe('%67 İLK AY İNDİRİMİ');
    expect(domNodes['.price-monthly-strike-text'][0].textContent).toBe('₺149,99');
    expect(domNodes['.price-monthly-strike-text'][0].style.display).toBe('inline');
    expect(domNodes['.price-monthly-primary-text'][0].textContent).toBe('₺49,99');
    expect(domNodes['.price-monthly-unit-text'][0].textContent).toBe('/ilk ay');
    expect(domNodes['.price-monthly-subtext'][0].textContent).toBe('İlk ay tanışma fiyatı ₺49,99 • Memnun kalırsanız ayda bir kahve fiyatına (₺149,99/ay)');
    expect(domNodes['.price-yearly-subtext, #plan-yearly-subtext, #settings-plan-sub-yearly'][0].textContent).toBe('Tüm yıl %67 indirim avantajı');
    expect(domNodes['.paywall-micro-intro-pill'][0].textContent).toBe('🔥 %67 İndirimle 30 Gün Dene');

    // Group B (First Month Free / ₺0) DOM verification
    vmCtx._p.apply({
      monthly: '₺149,99',
      monthlyPrice: 149.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺0',
      introMonthlyPrice: 0,
      introEligibility: 'eligible',
      introOfferType: 'free_trial',
    });
    expect(domNodes['.badge-trial-7d-hero'][0].textContent).toBe('🎁 İLK AY ÜCRETSİZ');
    expect(domNodes['.badge-trial-7d-flex, .badge-trial-7d'][0].textContent).toBe('İLK 30 GÜN ÜCRETSİZ');
    expect(domNodes['.price-monthly-strike-text'][0].textContent).toBe('₺149,99');
    expect(domNodes['.price-monthly-strike-text'][0].style.display).toBe('inline');
    expect(domNodes['.price-monthly-primary-text'][0].textContent).toBe('₺0');
    expect(domNodes['.price-monthly-unit-text'][0].textContent).toBe('/ilk ay');
    expect(domNodes['.price-monthly-subtext'][0].textContent).toBe('İlk ay ücretsiz deneyin • Memnun kalırsanız ayda bir kahve fiyatına (₺149,99/ay)');
    expect(domNodes['.paywall-micro-intro-pill'][0].textContent).toBe('🎁 30 Gün Ücretsiz Dene');

    vmCtx._p.apply({
      monthly: '₺149,99',
      monthlyPrice: 149.99,
      yearly: '₺599,99',
      yearlyPrice: 599.99,
      currencyCode: 'TRY',
      introMonthly: '₺49,99',
      introMonthlyPrice: 49.99,
      introEligibility: 'ineligible',
    });
    expect(domNodes['.price-monthly-strike-text'][0].style.display).toBe('none');
    expect(domNodes['.price-monthly-primary-text'][0].textContent).toBe('₺149,99');
    expect(domNodes['.price-monthly-unit-text'][0].textContent).toBe('/ay');
    expect(domNodes['.price-monthly-after-text'][0].textContent).toBe('Otomatik yenilenir');
    expect(domNodes['.price-monthly-subtext'][0].textContent).toBe('Ayda bir kahve fiyatına • 3 cihazda ortak aile kullanımı');
    expect(domNodes['.price-monthly-subtext'][0].textContent).not.toContain('49,99');
    expect(domNodes['.paywall-micro-intro-pill'][0].textContent).toBe('☕ Ayda Bir Kahve Fiyatına');

    // State 3a: Web preview client with zero prior trace -> 'unknown_new_user'
    const dpUnknownNew = vmCtx._p.dp({ monthly: '₺149,99', monthlyPrice: 149.99, yearly: '₺599,99', yearlyPrice: 599.99, currencyCode: 'TRY' });
    expect(dpUnknownNew.introEligibility).toBe('unknown_new_user');
    expect(dpUnknownNew.showIntroOffer).toBe(false);
    expect(dpUnknownNew.isStoreVerifiedIntro).toBe(false);
    expect(dpUnknownNew.isConditionalUnknownIntro).toBe(true);
    expect(vmCtx._p.cta('monthly', dpUnknownNew)).toBe('✨ İlk Ay %67 İndirimle (₺49,99) VIP Başlat');
    expect(vmCtx._p.legal('monthly', dpUnknownNew)).toContain('Uygun yeni abonelerde ilk ay');

    // State 3b: Native ReactNativeWebView before StoreKit/Play returns any intro offer -> 'ineligible' (NEVER claims unverified intro price)
    Object.assign(vmCtx.window, { ReactNativeWebView: { postMessage: () => {} } });
    const dpNativeUnverified = vmCtx._p.dp({ monthly: '₺149,99', monthlyPrice: 149.99, yearly: '₺599,99', yearlyPrice: 599.99, currencyCode: 'TRY' });
    expect(dpNativeUnverified.introEligibility).toBe('ineligible');
    expect(dpNativeUnverified.showIntroOffer).toBe(false);
    expect(dpNativeUnverified.isConditionalUnknownIntro).toBe(false);
    expect(vmCtx._p.cta('monthly', dpNativeUnverified)).toBe('🌙 Aylık VIP Başlat (₺149,99/ay)');
    Reflect.deleteProperty(vmCtx.window, 'ReactNativeWebView');

    // Care session protection: mishil_live_nursing_state & mishil_live_sleep_start protect active parent mid-session
    expect(vmCtx._p.care()).toBe(false);
    store.mishil_live_nursing_state = JSON.stringify({ activeSide: 'left', leftAccumMs: 15000, rightAccumMs: 0 });
    expect(vmCtx._p.care()).toBe(true);
    delete store.mishil_live_nursing_state;
    expect(vmCtx._p.care()).toBe(false);

    // RevenueCat native intro-offer & eligibility verification (Universal A/B Engine: Group B $0 FREE_TRIAL + Group A ₺49,99 PAID_INTRO)
    const rcPath = path.resolve(__dirname, '../features/subscription/revenuecat.ts');
    const rcSource = fs.readFileSync(rcPath, 'utf8');
    const rcTranspiled = ts.transpileModule(rcSource, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
    });
    let mockPlatformOS = 'ios';
    let mockEligStatus = 2; // INTRO_ELIGIBILITY_STATUS_ELIGIBLE
    let mockOfferingsPayload = null;
    const rcMod = { exports: {} };
    const rcRequire = (id) => {
      if (id === 'react-native') return { Platform: { get OS() { return mockPlatformOS; } } };
      if (id === 'expo-constants') return { __esModule: true, default: { expoConfig: { extra: {} } } };
      if (id.includes('constants/Config') || id === '@/constants/Config') return { Config: { REVENUECAT_API_KEY_IOS: 'appl_test_key', REVENUECAT_API_KEY_ANDROID: 'goog_test_key' } };
      if (id === 'react-native-purchases') {
        const purchasesMock = {
          LOG_LEVEL: { WARN: 'WARN' },
          INTRO_ELIGIBILITY_STATUS: {
            INTRO_ELIGIBILITY_STATUS_UNKNOWN: 0,
            INTRO_ELIGIBILITY_STATUS_INELIGIBLE: 1,
            INTRO_ELIGIBILITY_STATUS_ELIGIBLE: 2,
          },
          setLogLevel: () => {},
          configure: () => {},
          getOfferings: async () => mockOfferingsPayload,
          checkTrialOrIntroductoryPriceEligibility: async (pids) => ({ [pids[0]]: { status: mockEligStatus } }),
        };
        return { __esModule: true, default: purchasesMock, ...purchasesMock };
      }
      return require(id);
    };
    new Function('exports', 'require', 'module', '__filename', '__dirname', rcTranspiled.outputText)(
      rcMod.exports, rcRequire, rcMod, rcPath, path.dirname(rcPath)
    );
    return (async () => {
      // 1) iOS Group B ($0 FREE_TRIAL) + ELIGIBLE -> 'eligible', introOfferType = 'free_trial', introPrice = 0
      mockPlatformOS = 'ios';
      mockEligStatus = 2;
      mockOfferingsPayload = {
        current: {
          identifier: 'ab_group_b_free_month',
          availablePackages: [{
            identifier: '$rc_monthly',
            packageType: 'MONTHLY',
            product: {
              identifier: 'misil_monthly_trial',
              title: 'Mışıl Monthly Trial',
              description: 'VIP',
              priceString: '₺149,99',
              price: 149.99,
              currencyCode: 'TRY',
              introPrice: { price: 0, priceString: '₺0,00' },
            },
          }],
        },
      };
      const iosZeroTrialRes = await rcMod.exports.getOfferings();
      expect(iosZeroTrialRes[0].introEligibility).toBe('eligible');
      expect(iosZeroTrialRes[0].introOfferType).toBe('free_trial');
      expect(iosZeroTrialRes[0].introPrice).toBe(0);

      // 1b) iOS Group B ($0 FREE_TRIAL) + INELIGIBLE (returning user) -> 'ineligible', introOfferType = 'none'
      mockEligStatus = 1;
      const iosIneligibleTrialRes = await rcMod.exports.getOfferings();
      expect(iosIneligibleTrialRes[0].introEligibility).toBe('ineligible');
      expect(iosIneligibleTrialRes[0].introOfferType).toBe('none');

      // 2) iOS Group A (paid ₺49,99 intro) + ELIGIBLE -> 'eligible', introOfferType = 'paid_intro', introPrice = 49.99
      mockEligStatus = 2;
      mockOfferingsPayload.current.availablePackages[0].product.identifier = 'misil_monthly';
      mockOfferingsPayload.current.availablePackages[0].product.introPrice = { price: 49.99, priceString: '₺49,99' };
      const iosPaidIntroRes = await rcMod.exports.getOfferings();
      expect(iosPaidIntroRes[0].introEligibility).toBe('eligible');
      expect(iosPaidIntroRes[0].introOfferType).toBe('paid_intro');
      expect(iosPaidIntroRes[0].introPrice).toBe(49.99);
      expect(iosPaidIntroRes[0].introPriceString).toBe('₺49,99');

      // 3) Android Group A multi-phase subscriptionOption (Phase 1: 49.99 TRY -> Phase 2: 149.99 TRY)
      mockPlatformOS = 'android';
      mockOfferingsPayload = {
        current: {
          identifier: 'default',
          availablePackages: [{
            identifier: '$rc_monthly',
            packageType: 'MONTHLY',
            product: {
              identifier: 'misilaylik:misilaylik',
              title: 'Mışıl Aylık',
              description: 'VIP',
              priceString: '₺49,99',
              price: 49.99,
              currencyCode: 'TRY',
              subscriptionOptions: [
                {
                  id: 'misilaylik',
                  isBasePlan: true,
                  pricingPhases: [
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
                {
                  id: 'misilaylik:intro-first-month',
                  fullPricePhase: { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  pricingPhases: [
                    { price: { amountMicros: 49990000, formatted: '₺49,99', currencyCode: 'TRY' } },
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
              ],
            },
          }],
        },
      };
      const androidPaidIntroRes = await rcMod.exports.getOfferings();
      expect(androidPaidIntroRes[0].introEligibility).toBe('eligible');
      expect(androidPaidIntroRes[0].introOfferType).toBe('paid_intro');
      expect(androidPaidIntroRes[0].introPrice).toBe(49.99);
      expect(androidPaidIntroRes[0].introPriceString).toBe('₺49,99');
      expect(androidPaidIntroRes[0].price).toBe(149.99);
      expect(androidPaidIntroRes[0].priceString).toBe('₺149,99');

      // 4) Android Group B multi-phase FREE_TRIAL subscriptionOption (Phase 1: 0 TRY -> Phase 2: 149.99 TRY)
      mockOfferingsPayload = {
        current: {
          identifier: 'ab_free_trial',
          availablePackages: [{
            identifier: '$rc_monthly',
            packageType: 'MONTHLY',
            product: {
              identifier: 'misilaylik_trial:misilaylik',
              title: 'Mışıl Aylık Deneme',
              description: 'VIP',
              priceString: 'Ücretsiz',
              price: 0,
              currencyCode: 'TRY',
              subscriptionOptions: [
                {
                  id: 'misilaylik_trial',
                  isBasePlan: true,
                  pricingPhases: [
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
                {
                  id: 'misilaylik_trial:free-first-month',
                  fullPricePhase: { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  pricingPhases: [
                    { price: { amountMicros: 0, formatted: 'Ücretsiz', currencyCode: 'TRY' } },
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
              ],
            },
          }],
        },
      };
      const androidFreeTrialRes = await rcMod.exports.getOfferings();
      expect(androidFreeTrialRes[0].introEligibility).toBe('eligible');
      expect(androidFreeTrialRes[0].introOfferType).toBe('free_trial');
      expect(androidFreeTrialRes[0].introPrice).toBe(0);
      expect(androidFreeTrialRes[0].introPriceString).toBe('₺0');
      expect(androidFreeTrialRes[0].price).toBe(149.99);
      expect(androidFreeTrialRes[0].priceString).toBe('₺149,99');

      // 5) Simultaneous A + B (%50 / %50 Split) on same Android product (both intro-first-month 49.99 & free-first-month 0 TRY active):
      //    setPreferredAbVariant('group_a') -> deterministic 49.99 TRY paid_intro
      //    setPreferredAbVariant('group_b') -> deterministic 0 TRY free_trial
      mockOfferingsPayload = {
        current: {
          identifier: 'default',
          availablePackages: [{
            identifier: '$rc_monthly',
            packageType: 'MONTHLY',
            product: {
              identifier: 'misilaylik:misilaylik',
              title: 'Mışıl Aylık',
              description: 'VIP',
              priceString: '₺149,99',
              price: 149.99,
              currencyCode: 'TRY',
              subscriptionOptions: [
                {
                  id: 'misilaylik',
                  isBasePlan: true,
                  pricingPhases: [
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
                {
                  id: 'misilaylik:intro-first-month',
                  fullPricePhase: { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  pricingPhases: [
                    { price: { amountMicros: 49990000, formatted: '₺49,99', currencyCode: 'TRY' } },
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
                {
                  id: 'misilaylik:free-first-month',
                  fullPricePhase: { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  pricingPhases: [
                    { price: { amountMicros: 0, formatted: 'Ücretsiz', currencyCode: 'TRY' } },
                    { price: { amountMicros: 149990000, formatted: '₺149,99', currencyCode: 'TRY' } },
                  ],
                },
              ],
            },
          }],
        },
      };
      rcMod.exports.setPreferredAbVariant('group_a');
      const splitARes = await rcMod.exports.getOfferings();
      expect(splitARes[0].introOfferType).toBe('paid_intro');
      expect(splitARes[0].introPrice).toBe(49.99);

      rcMod.exports.setPreferredAbVariant('group_b');
      const splitBRes = await rcMod.exports.getOfferings();
      expect(splitBRes[0].introOfferType).toBe('free_trial');
      expect(splitBRes[0].introPrice).toBe(0);

      // 6) Deterministic device FNV-1a cohort assignment & selectPackageForPlan across multiple offerings
      const v1 = rcMod.exports.assignDeterministicAbVariant('device_seed_alpha');
      const v2 = rcMod.exports.assignDeterministicAbVariant('device_seed_alpha');
      expect(v1).toBe(v2);
      expect(['group_a', 'group_b']).toContain(v1);

      const multiPackages = [
        { identifier: '$rc_monthly', packageType: 'MONTHLY', productId: 'misil_monthly', introOfferType: 'paid_intro', introPrice: 49.99, priceString: '₺149,99' },
        { identifier: '$rc_monthly_trial', packageType: 'MONTHLY', productId: 'misil_monthly_trial', introOfferType: 'free_trial', introPrice: 0, priceString: '₺149,99' },
      ];
      expect(rcMod.exports.selectPackageForPlan(multiPackages, 'monthly', 'group_a').productId).toBe('misil_monthly');
      expect(rcMod.exports.selectPackageForPlan(multiPackages, 'monthly', 'group_b').productId).toBe('misil_monthly_trial');
      rcMod.exports.setPreferredAbVariant('auto');
    })();
  });
});
