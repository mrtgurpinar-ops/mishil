import * as Notifications from 'expo-notifications';
import { Platform } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import type { AppLang } from '../../lib/storage';
import { cancelAllUniversalNotifications } from './universalNotificationBridge';

export type CareLang = AppLang;
export type RoutineFrequencyMode = 'daily' | 'smart_4d';
export type BabyAgeBracket = 'newborn_0_3m' | 'infant_4_8m' | 'toddler_9m_plus';

/**
 * iOS 64 yerel bildirim limitine karşı ortak kota bütçesi:
 * Care (max 14) + SweetSpot (max 1) + Universal (max 40) = 55 <= 64 (IOS_SAFE_TOTAL_CAP).
 */
export const CARE_WINDOW_DAYS = 14;

let careSyncGeneration = 0;
let careQueueTail: Promise<void> = Promise.resolve();

function enqueueCareSerialized<T>(fn: () => Promise<T>): Promise<T> {
  const run = careQueueTail.then(fn, fn);
  careQueueTail = run.then(
    () => undefined,
    () => undefined
  );
  return run;
}

export function __resetCareNotificationEngineForTests(): void {
  careSyncGeneration = 0;
  careQueueTail = Promise.resolve();
}

export const GENERIC_BABY_NAMES = new Set([
  'Bebeğim',
  'Bebeğiniz',
  'My Baby',
  'Your Baby',
  'Mein Baby',
  'Dein Baby',
  'Ihr Baby',
]);

export function normalizeCareLang(raw?: string | null): CareLang {
  if (!raw || typeof raw !== 'string') return 'tr';
  const clean = raw.trim().toLowerCase();
  if (!clean) return 'tr';
  if (clean.startsWith('tr')) return 'tr';
  if (clean.startsWith('de')) return 'de';
  return 'en';
}

export interface NotificationSettings {
  vaccineEnabled: boolean;
  routineSleepEnabled: boolean;
  leapWeeksEnabled: boolean;
  sweetSpotAlertEnabled?: boolean;
  routineTime: string; // e.g. "20:30"
  routineFrequency?: RoutineFrequencyMode; // 'daily' (her akşam) veya 'smart_4d' (haftada 4 gün)
  lang?: CareLang;
  vaccineCountry?: string; // ISO-3166-1 alpha-2 (e.g. 'TR', 'DE', 'GB', 'US', 'CH', 'AZ', 'KZ')
}

export interface BabyProfileData {
  babyName?: string;
  babyBdate?: string; // YYYY-MM-DD
  lang?: CareLang | string;
  vaccineCountry?: string;
  isLiveSleepingToday?: boolean; // O akşam zaten Canlı Uyku Sayacı çalışıyorsa "Uyudu mu?" bildirimini susturur
  completedVaccineMonths?: number[]; // Aşı defterinde "Tamamlandı" işaretlenen ayların bildirimini susturur
}

export interface VaccineMilestoneItem {
  day: number;
  month: number;
  label: string;
  labelEn: string;
  labelDe?: string;
}

export interface CareNotificationPlanItem {
  id: string;
  date: Date;
  title: string;
  body: string;
  type: 'VACCINE' | 'LEAP' | 'ROUTINE_SLEEP';
  priority: number; // 1: VACCINE, 2: LEAP, 3: ROUTINE_SLEEP
  variantIndex?: number;
  ageBracket?: BabyAgeBracket;
}

export interface RoutineNotificationVariant {
  id: string;
  ageBrackets: BabyAgeBracket[]; // Hangi yaş gruplarına uygun
  weekendOnly?: boolean;
  title: Record<CareLang, (babyName: string) => string>;
  body: Record<CareLang, (babyName: string) => string>;
}

export const DEFAULT_NOTIFICATION_SETTINGS: NotificationSettings = {
  vaccineEnabled: true,
  routineSleepEnabled: true,
  leapWeeksEnabled: true,
  sweetSpotAlertEnabled: true,
  routineTime: '20:30',
  routineFrequency: 'daily',
  lang: 'tr',
};

export const STORAGE_KEY_NOTIFICATION_SETTINGS = '@mishil_notification_settings';

/**
 * Bebeğin doğum tarihine göre yaş dilimini ('newborn_0_3m' | 'infant_4_8m' | 'toddler_9m_plus') hesaplar.
 */
export function resolveBabyAgeBracket(birthDate: Date | null, targetDate: Date): BabyAgeBracket {
  if (!birthDate) return 'infant_4_8m';
  const ageDays = Math.max(0, Math.floor((targetDate.getTime() - birthDate.getTime()) / (24 * 60 * 60 * 1000)));
  if (ageDays <= 105) return 'newborn_0_3m'; // 0 - 3.5 ay (4. Trimester)
  if (ageDays <= 255) return 'infant_4_8m';  // 3.5 - 8.5 ay (Sirkadiyen Ritim & Uyku Gerilemesi)
  return 'toddler_9m_plus';                  // 9+ ay (Derin Uyku & Rutin İstikrarı)
}

/**
 * Bildirim Yorgunluğunu (Notification Fatigue) Önleyen 10'lu Zengin & Yaşa/Güne Duyarlı Akşam Bildirim Havuzu.
 * - Ardışık hiçbir gün aynı başlık/gövde gönderilmez.
 * - Yenidoğan (0-3 ay), Sirkadiyen Bebek (4-8 ay) ve Büyük Bebek (9+ ay) için pediatrik olarak farklı ses ve ipuçları sunar.
 */
export const ROUTINE_SLEEP_VARIANTS: RoutineNotificationVariant[] = [
  {
    id: 'v01_peaceful_checkin',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `🌙 ${b} mışıl mışıl uyudu mu?`,
      en: (b) => `🌙 Is ${b} sleeping peacefully?`,
      de: (b) => `🌙 Schläft ${b} schon friedlich?`,
    },
    body: {
      tr: () => `Uykuya dalmakta zorlanıyorsa, pışpışlama ve anne karnı seslerini tek dokunuşla başlatabilirsiniz.`,
      en: () => `If settling is tough tonight, you can start womb and rhythmic shushing sounds with a single tap.`,
      de: () => `Falls das Einschlafen heute Abend schwerfällt, kannst du Mutterleibs- und Sch-Sch-Klänge mit einem Tippen starten.`,
    },
  },
  {
    id: 'v02_misilspot_cortisol_guard',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `✨ ${b} için MışılSpot™ Akşam Penceresi`,
      en: (b) => `✨ MışılSpot™ Evening Window for ${b}`,
      de: (b) => `✨ MışılSpot™ Abendfenster für ${b}`,
    },
    body: {
      tr: () => `Aşırı yorgunluk (kortizol artışı) başlamadan 15 dk önce odayı loşlaştırmak gece uyanmalarını belirgin azaltır.`,
      en: () => `Dimming the room 15 minutes before overtiredness kicks in helps prevent extra night wakings.`,
      de: () => `Das Zimmer 15 Min. vor Übermüdung abzudunkeln hilft, nächtliches Aufwachen deutlich zu reduzieren.`,
    },
  },
  {
    id: 'v03_newborn_4th_trimester_womb',
    ageBrackets: ['newborn_0_3m'],
    title: {
      tr: (b) => `🤰 ${b} için Anne Karnı Huzuru`,
      en: (b) => `🤰 Womb Comfort for ${b}`,
      de: (b) => `🤰 Geborgenheit wie im Mutterleib für ${b}`,
    },
    body: {
      tr: () => `İlk aylarda akşam huzursuzluğu çok doğaldır. 72 BPM Kalp Atışı ve Anne Mırıltısı ile tanıdık güven hissini açabilirsiniz.`,
      en: () => `Evening cluster fussiness is normal in the first months. Try 72 BPM Heartbeat & Maternal Humming for familiar comfort.`,
      de: () => `Abendliche Unruhe ist in den ersten Monaten ganz normal. 72-BPM-Herzschlag und Mamas Summen schenken vertraute Ruhe.`,
    },
  },
  {
    id: 'v04_amber_nightlight_feeding',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m'],
    title: {
      tr: (b) => `🕯️ ${b} ile Gece Emzirmesi & Kehribar Işık`,
      en: (b) => `🕯️ Night Feeding & Warm Amber Light for ${b}`,
      de: (b) => `🕯️ Nächtliches Stillen & Bernsteinfarbenes Licht für ${b}`,
    },
    body: {
      tr: () => `Gece emzirmesi veya alt değişiminde mavi ışık yerine Mışıl'ın loş kehribar gece lambasını açarak melatonin salgısını koruyun.`,
      en: () => `During night feeds or diaper changes, use Mışıl's warm amber nightlight instead of bright room lights to protect melatonin.`,
      de: () => `Nutze beim nächtlichen Stillen oder Wickeln das warme Bernstein-Nachtlicht statt grellem Licht, um Melatonin zu schützen.`,
    },
  },
  {
    id: 'v05_felt_piano_pink_noise_mixer',
    ageBrackets: ['infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `🎹 ${b} için Keçe Piyano & Pembe Gürültü`,
      en: (b) => `🎹 Felt Piano & Pink Noise Mix for ${b}`,
      de: (b) => `🎹 Filzklavier & Rosa Rauschen für ${b}`,
    },
    body: {
      tr: () => `Bu akşam akustik mikserde Clair de Lune Keçe Piyano ile hafif Yağmur sesini karıştırarak derin uyku geçişini destekleyin.`,
      en: () => `Tonight, try blending Clair de Lune Felt Piano with gentle Rain in the sound mixer to support deeper sleep cycles.`,
      de: () => `Kombiniere heute Abend Clair de Lune Filzklavier mit sanftem Regen im Mixer für einen ruhigen Übergang in den Tiefschlaf.`,
    },
  },
  {
    id: 'v06_parent_compassion_night_watch',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `💛 Bugün ${b} ile Harika Bir İş Çıkardınız`,
      en: (b) => `💛 You Did a Wonderful Job with ${b} Today`,
      de: (b) => `💛 Du hast heute Großartiges mit ${b} geleistet`,
    },
    body: {
      tr: () => `Gece nöbetinde yalnız değilsiniz; yorulduğunuzda Canlı Uyku ekranından eşinize tek dokunuşla nöbet/su fısıltısı gönderebilirsiniz.`,
      en: () => `You're not alone on night duty—send a one-tap partner whisper for water or a shift handoff right from the Live Sleep screen.`,
      de: () => `Du bist nachts nicht allein: Sende deinem Partner direkt aus dem Live-Schlaf-Bildschirm mit einem Tippen eine Flüster-Nachricht.`,
    },
  },
  {
    id: 'v07_sleep_timer_quick_log',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `⏱️ ${b} Uykuya Geçtiyse Sayacı Başlatın`,
      en: (b) => `⏱️ Start the Live Timer When ${b} Drifts Off`,
      de: (b) => `⏱️ Starte den Live-Timer, sobald ${b} einschläft`,
    },
    body: {
      tr: () => `Gece uykusunu tek dokunuşla kaydetmek yarın sabahki ilk MışılSpot™ uyku penceresini dakikası dakikasına hesaplar.`,
      en: () => `Logging bedtime with one tap lets MışılSpot™ calculate tomorrow morning's first nap window down to the minute.`,
      de: () => `Wenn du den Nachtschlaf mit einem Tippen startest, berechnet MışılSpot™ morgen früh das erste Wachfenster minutengenau.`,
    },
  },
  {
    id: 'v08_celtic_harp_432hz_deep_sleep',
    ageBrackets: ['infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `🎶 ${b} için 432 Hz Kelt Uyku Arpı`,
      en: (b) => `🎶 432 Hz Celtic Sleep Harp for ${b}`,
      de: (b) => `🎶 432-Hz Keltische Schlafharfe für ${b}`,
    },
    body: {
      tr: () => `Kilit ekranında kesintisiz çalan Kelt Uyku Arpı ve Ahşap Kalimba, evdeki ani sesleri maskeleyerek uykuyu korur.`,
      en: () => `Lock-screen Celtic Sleep Harp and Organic Kalimba softly mask household noises so your baby stays asleep longer.`,
      de: () => `Keltische Schlafharfe und Kalimba bei gesperrtem Bildschirm blenden Alltagsgeräusche sanft aus und schützen den Schlaf.`,
    },
  },
  {
    id: 'v09_nanny_coach_night_question',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m', 'toddler_9m_plus'],
    title: {
      tr: (b) => `👵 ${b} Bu Akşam Sık mı Uyanıyor?`,
      en: (b) => `👵 Is ${b} Waking Frequently Tonight?`,
      de: (b) => `👵 Wacht ${b} heute Abend öfter auf?`,
    },
    body: {
      tr: () => `Oda sıcaklığı (20–22°C) veya uyku gerilemesi aklınıza takıldıysa 7/24 Mışıl Dadı™'ya bebeğinizin ayına özel danışabilirsiniz.`,
      en: () => `Wondering about room temperature (20–22°C) or a sleep regression? Ask 24/7 Mışıl Nanny™ for age-tailored guidance.`,
      de: () => `Fragen zur Raumtemperatur (20–22°C) oder Schlafregression? Frag Mışıl Nanny™ rund um die Uhr nach altersgerechten Tipps.`,
    },
  },
  {
    id: 'v10_weekend_family_rhythm',
    ageBrackets: ['newborn_0_3m', 'infant_4_8m', 'toddler_9m_plus'],
    weekendOnly: true,
    title: {
      tr: (b) => `🏡 ${b} ile Huzurlu Bir Hafta Sonu Akşamı`,
      en: (b) => `🏡 A Calm Weekend Evening with ${b}`,
      de: (b) => `🏡 Ein ruhiger Wochenendabend mit ${b}`,
    },
    body: {
      tr: () => `Hafta sonu temposunda bile akşam uyku saatini ±30 dk koruyarak Pazartesi uyku düzenini zahmetsizce güvenceye alın.`,
      en: () => `Keeping bedtime within ±30 minutes on weekends protects your baby's circadian rhythm for an easy Monday morning.`,
      de: () => `Wenn die Einschlafzeit am Wochenende innerhalb von ±30 Min. bleibt, startet ihr entspannt in die neue Woche.`,
    },
  },
];

// T.C. Sağlık Bakanlığı Çocukluk Dönemi Aşı Takvimi Kilometre Taşları (Varsayılan / TR)
export const VACCINE_MILESTONES: VaccineMilestoneItem[] = [
  { day: 30, month: 1, label: '1. Ay Aşıları (Hepatit B 2. doz)', labelEn: 'Month 1 Vaccines (Hepatitis B Dose 2)', labelDe: '1. Monat Impfungen (Hepatitis B 2. Dosis)' },
  { day: 60, month: 2, label: '2. Ay Aşıları (Verem/BCG, 5\'li Karma 1. doz, KPA 1. doz)', labelEn: 'Month 2 Vaccines (DTaP-IPV-Hib Dose 1, PCV13 Dose 1, BCG / Rotavirus per local schedule)', labelDe: '2. Monat Impfungen (Kombi-Impfung 1. Dosis, Pneumokokken 1. Dosis)' },
  { day: 120, month: 4, label: '4. Ay Aşıları (5\'li Karma 2. doz, KPA 2. doz)', labelEn: 'Month 4 Vaccines (DTaP-IPV-Hib Dose 2, PCV13 Dose 2)', labelDe: '4. Monat Impfungen (Kombi-Impfung 2. Dosis, Pneumokokken 2. Dosis)' },
  { day: 180, month: 6, label: '6. Ay Aşıları (Hepatit B 3. doz, 5\'li Karma 3. doz, Çocuk Felci)', labelEn: 'Month 6 Vaccines (Hepatitis B Dose 3, DTaP-IPV-Hib Dose 3)', labelDe: '6. Monat Impfungen (Hepatitis B 3. Dosis, Kombi-Impfung 3. Dosis)' },
  { day: 270, month: 9, label: '9. Ay Aşıları (Meningokok / Kızamık Kontrolü)', labelEn: 'Month 9 Vaccines (Meningococcal / Measles Checkup)', labelDe: '9. Monat Impfungen (Meningokokken- / Masern-Kontrolle)' },
  { day: 365, month: 12, label: '12. Ay Aşıları (KKK, Suçiçeği, KPA Pekiştirme)', labelEn: 'Month 12 Vaccines (MMR, Varicella, PCV13 Booster)', labelDe: '12. Monat Impfungen (MMR, Windpocken, Pneumokokken-Auffrischung)' },
  { day: 540, month: 18, label: '18. Ay Aşıları (5\'li Karma Pekiştirme, Çocuk Felci, Hepatit A 1. doz)', labelEn: 'Month 18 Vaccines (DTaP-IPV-Hib Booster, Hepatitis A Dose 1)', labelDe: '18. Monat Impfungen (Kombi-Auffrischung, Hepatitis A 1. Dosis)' },
  { day: 720, month: 24, label: '24. Ay Aşıları (Hepatit A 2. doz)', labelEn: 'Month 24 Vaccines (Hepatitis A Dose 2)', labelDe: '24. Monat Impfungen (Hepatitis A 2. Dosis)' },
];

export const VACCINE_MILESTONES_BY_PROTOCOL: Record<string, VaccineMilestoneItem[]> = {
  TR: VACCINE_MILESTONES,
  // ABD & Kanada (CDC / AAP / NACI): 1, 2, 4, 6, 12, 15, 18. Aylar
  US_CDC: [
    { day: 30, month: 1, label: '1. Ay Aşıları (Hepatit B 2. doz)', labelEn: 'Month 1 Vaccines (Hepatitis B Dose 2)', labelDe: '1. Monat Impfungen (Hepatitis B 2. Dosis)' },
    { day: 60, month: 2, label: '2. Ay Aşıları (DTaP, IPV, Hib, PCV, Rotavirüs 1. doz)', labelEn: 'Month 2 Vaccines (DTaP, IPV, Hib, PCV, Rotavirus Dose 1)', labelDe: '2. Monat Impfungen (DTaP, IPV, Hib, Pneumokokken, Rotaviren 1. Dosis)' },
    { day: 120, month: 4, label: '4. Ay Aşıları (DTaP, IPV, Hib, PCV, Rotavirüs 2. doz)', labelEn: 'Month 4 Vaccines (DTaP, IPV, Hib, PCV, Rotavirus Dose 2)', labelDe: '4. Monat Impfungen (DTaP, IPV, Hib, Pneumokokken, Rotaviren 2. Dosis)' },
    { day: 180, month: 6, label: '6. Ay Aşıları (DTaP, IPV, PCV, Rotavirüs, Hepatit B 3. doz, Grip)', labelEn: 'Month 6 Vaccines (DTaP, IPV, PCV, Rotavirus, HepB Dose 3, Flu)', labelDe: '6. Monat Impfungen (DTaP, IPV, Pneumokokken, Rotaviren, HepB 3. Dosis, Grippe)' },
    { day: 365, month: 12, label: '12. Ay Aşıları (MMR, Suçiçeği, PCV Rapel, Hepatit A 1. doz)', labelEn: 'Month 12 Vaccines (MMR, Varicella, PCV Booster, Hepatitis A Dose 1)', labelDe: '12. Monat Impfungen (MMR, Windpocken, Pneumokokken-Auffrischung, Hepatitis A 1. Dosis)' },
    { day: 450, month: 15, label: '15. Ay Aşıları (DTaP Pekiştirme, Hib Pekiştirme)', labelEn: 'Month 15 Vaccines (DTaP Booster, Hib Booster)', labelDe: '15. Monat Impfungen (DTaP- & Hib-Auffrischung)' },
    { day: 540, month: 18, label: '18. Ay Aşıları (Hepatit A 2. doz)', labelEn: 'Month 18 Vaccines (Hepatitis A Dose 2)', labelDe: '18. Monat Impfungen (Hepatitis A 2. Dosis)' },
  ],
  // Birleşik Krallık & İrlanda (NHS / HSE): 2, 3, 4 ve 12. Aylar (8, 12, 16 Hafta)
  UK_NHS: [
    { day: 60, month: 2, label: '2. Ay / 8. Hafta Aşıları (6\'lı Karma 1. doz, Rotavirüs 1. doz, MenB 1. doz)', labelEn: '8-Week / Month 2 Vaccines (6-in-1 Dose 1, Rotavirus Dose 1, MenB Dose 1)', labelDe: '8. Woche / 2. Monat Impfungen (6-fach 1. Dosis, Rotaviren 1. Dosis, MenB 1. Dosis)' },
    { day: 90, month: 3, label: '3. Ay / 12. Hafta Aşıları (6\'lı Karma 2. doz, PCV 1. doz, Rotavirüs 2. doz)', labelEn: '12-Week / Month 3 Vaccines (6-in-1 Dose 2, PCV Dose 1, Rotavirus Dose 2)', labelDe: '12. Woche / 3. Monat Impfungen (6-fach 2. Dosis, Pneumokokken 1. Dosis, Rotaviren 2. Dosis)' },
    { day: 120, month: 4, label: '4. Ay / 16. Hafta Aşıları (6\'lı Karma 3. doz, MenB 2. doz)', labelEn: '16-Week / Month 4 Vaccines (6-in-1 Dose 3, MenB Dose 2)', labelDe: '16. Woche / 4. Monat Impfungen (6-fach 3. Dosis, MenB 2. Dosis)' },
    { day: 365, month: 12, label: '12. Ay Aşıları (Hib/MenC, PCV Rapel, MMR 1. doz, MenB Rapel)', labelEn: 'Month 12 Vaccines (Hib/MenC, PCV Booster, MMR Dose 1, MenB Booster)', labelDe: '12. Monat Impfungen (Hib/MenC, Pneumokokken-Auffrischung, MMR 1. Dosis, MenB-Auffrischung)' },
  ],
  // Batı & Kuzey Avrupa / DACH (ECDC / STIKO / Österreichischer Impfplan 2+1 Şeması): 2, 4, 11, 12, 15. Aylar
  EU_2PLUS1: [
    { day: 60, month: 2, label: '2. Ay Aşıları (6\'lı Karma 1. doz, Pnömokok 1. doz, Rotavirüs 1. doz)', labelEn: 'Month 2 Vaccines (6-in-1 Hexavalent Dose 1, PCV Dose 1, Rotavirus Dose 1)', labelDe: '2. Monat Impfungen (6-fach-Impfung 1. Dosis, Pneumokokken 1. Dosis, Rotaviren 1. Dosis)' },
    { day: 120, month: 4, label: '4. Ay Aşıları (6\'lı Karma 2. doz, Pnömokok 2. doz, Rotavirüs 2. doz)', labelEn: 'Month 4 Vaccines (6-in-1 Hexavalent Dose 2, PCV Dose 2, Rotavirus Dose 2)', labelDe: '4. Monat Impfungen (6-fach-Impfung 2. Dosis, Pneumokokken 2. Dosis, Rotaviren 2. Dosis)' },
    { day: 330, month: 11, label: '11. Ay Aşıları (6\'lı Karma 3. doz, Pnömokok Rapel, MMR 1. doz, Suçiçeği 1. doz)', labelEn: 'Month 11 Vaccines (6-in-1 Dose 3, PCV Booster, MMR Dose 1, Varicella Dose 1)', labelDe: '11. Monat Impfungen (6-fach 3. Dosis, Pneumokokken-Auffrischung, MMR 1. Dosis, Windpocken 1. Dosis)' },
    { day: 365, month: 12, label: '12. Ay Aşıları (Meningokok C / B)', labelEn: 'Month 12 Vaccines (Meningococcal C / B)', labelDe: '12. Monat Impfungen (Meningokokken C / B)' },
    { day: 450, month: 15, label: '15. Ay Aşıları (MMR 2. doz, Suçiçeği 2. doz)', labelEn: 'Month 15 Vaccines (MMR Dose 2, Varicella Dose 2)', labelDe: '15. Monat Impfungen (MMR 2. Dosis, Windpocken 2. Dosis)' },
  ],
  // İsviçre (BAG / EKIF): 2, 4, 9, 12. Aylar
  CH_BAG: [
    { day: 60, month: 2, label: '2. Ay Aşıları (6\'lı Karma 1. doz, PCV 1. doz, Rotavirüs 1. doz)', labelEn: 'Month 2 Vaccines (6-in-1 Dose 1, PCV Dose 1, Rotavirus Dose 1)', labelDe: '2. Monat BAG-Impfungen (6-fach-Impfung 1. Dosis, Pneumokokken 1. Dosis, Rotaviren 1. Dosis)' },
    { day: 120, month: 4, label: '4. Ay Aşıları (6\'lı Karma 2. doz, PCV 2. doz, Rotavirüs 2. doz)', labelEn: 'Month 4 Vaccines (6-in-1 Dose 2, PCV Dose 2, Rotavirus Dose 2)', labelDe: '4. Monat BAG-Impfungen (6-fach-Impfung 2. Dosis, Pneumokokken 2. Dosis, Rotaviren 2. Dosis)' },
    { day: 270, month: 9, label: '9. Ay Aşıları (MMR 1. doz)', labelEn: 'Month 9 Vaccines (MMR Dose 1)', labelDe: '9. Monat BAG-Impfungen (MMR 1. Dosis)' },
    { day: 365, month: 12, label: '12. Ay Aşıları (6\'lı Karma 3. doz, PCV Rapel, MMR 2. doz, Suçiçeği, MenACWY)', labelEn: 'Month 12 Vaccines (6-in-1 Dose 3, PCV Booster, MMR Dose 2, Varicella, MenACWY)', labelDe: '12. Monat BAG-Impfungen (6-fach 3. Dosis, Pneumokokken-Booster, MMR 2. Dosis, Windpocken, MenACWY)' },
  ],
  // Türk Devletleri & BDT (AZ, KZ, UZ, KG, TM, GE, RU, UA): 2, 3, 4, 6, 12, 18. Aylar
  CIS_TURKIC: [
    { day: 60, month: 2, label: '2. Ay Aşıları (Karma Aşı 1. doz, Pnömokok 1. doz, Rotavirüs 1. doz)', labelEn: 'Month 2 Vaccines (Hexa/Pentavalent Dose 1, PCV Dose 1, Rotavirus Dose 1)', labelDe: '2. Monat Impfungen (Kombi-Impfung 1. Dosis, Pneumokokken 1. Dosis, Rotaviren 1. Dosis)' },
    { day: 90, month: 3, label: '3. Ay Aşıları (Karma Aşı 2. doz, Rotavirüs 2. doz)', labelEn: 'Month 3 Vaccines (Hexa/Pentavalent Dose 2, Rotavirus Dose 2)', labelDe: '3. Monat Impfungen (Kombi-Impfung 2. Dosis, Rotaviren 2. Dosis)' },
    { day: 120, month: 4, label: '4. Ay Aşıları (Karma Aşı 3. doz, Pnömokok 2. doz)', labelEn: 'Month 4 Vaccines (Hexa/Pentavalent Dose 3, PCV Dose 2)', labelDe: '4. Monat Impfungen (Kombi-Impfung 3. Dosis, Pneumokokken 2. Dosis)' },
    { day: 180, month: 6, label: '6. Ay Aşıları (Hepatit B 3. doz, Çocuk Felci)', labelEn: 'Month 6 Vaccines (Hepatitis B Dose 3, Polio)', labelDe: '6. Monat Impfungen (Hepatitis B 3. Dosis, Polio)' },
    { day: 365, month: 12, label: '12. Ay Aşıları (KKK/MMR, Suçiçeği, Pnömokok Pekiştirme)', labelEn: 'Month 12 Vaccines (MMR, Varicella, PCV Booster)', labelDe: '12. Monat Impfungen (MMR, Windpocken, Pneumokokken-Auffrischung)' },
    { day: 540, month: 18, label: '18. Ay Aşıları (Karma Pekiştirme, Hepatit A)', labelEn: 'Month 18 Vaccines (DTP-IPV-Hib Booster, Hepatitis A)', labelDe: '18. Monat Impfungen (Kombi-Auffrischung, Hepatitis A)' },
  ],
  // Avustralya & Yeni Zelanda (NIP): 2, 4, 6, 12, 18. Aylar
  AU_NIP: [
    { day: 60, month: 2, label: '2. Ay Aşıları (6\'lı Karma 1. doz, PCV 1. doz, Rotavirüs 1. doz, MenB 1. doz)', labelEn: 'Month 2 Vaccines (6-in-1 Dose 1, PCV Dose 1, Rotavirus Dose 1, MenB Dose 1)', labelDe: '2. Monat Impfungen (6-fach 1. Dosis, Pneumokokken 1. Dosis, Rotaviren 1. Dosis, MenB 1. Dosis)' },
    { day: 120, month: 4, label: '4. Ay Aşıları (6\'lı Karma 2. doz, PCV 2. doz, Rotavirüs 2. doz, MenB 2. doz)', labelEn: 'Month 4 Vaccines (6-in-1 Dose 2, PCV Dose 2, Rotavirus Dose 2, MenB Dose 2)', labelDe: '4. Monat Impfungen (6-fach 2. Dosis, Pneumokokken 2. Dosis, Rotaviren 2. Dosis, MenB 2. Dosis)' },
    { day: 180, month: 6, label: '6. Ay Aşıları (6\'lı Karma 3. doz)', labelEn: 'Month 6 Vaccines (6-in-1 Dose 3)', labelDe: '6. Monat Impfungen (6-fach 3. Dosis)' },
    { day: 365, month: 12, label: '12. Ay Aşıları (MMR, MenACWY, PCV Rapel, MenB Rapel)', labelEn: 'Month 12 Vaccines (MMR, MenACWY, PCV Booster, MenB Booster)', labelDe: '12. Monat Impfungen (MMR, MenACWY, Pneumokokken- & MenB-Auffrischung)' },
    { day: 540, month: 18, label: '18. Ay Aşıları (MMRV, DTPa, Hib Pekiştirme)', labelEn: 'Month 18 Vaccines (MMRV, DTPa, Hib Booster)', labelDe: '18. Monat Impfungen (MMRV, DTPa, Hib-Auffrischung)' },
  ],
};

const COUNTRY_TO_NOTIFICATION_PROTOCOL: Record<string, string> = {
  TR: 'TR', CY: 'TR',
  US: 'US_CDC', CA: 'US_CDC', PR: 'US_CDC',
  GB: 'UK_NHS', UK: 'UK_NHS', IE: 'UK_NHS',
  CH: 'CH_BAG', LI: 'CH_BAG',
  DE: 'EU_2PLUS1', AT: 'EU_2PLUS1', NL: 'EU_2PLUS1', BE: 'EU_2PLUS1', LU: 'EU_2PLUS1',
  FR: 'EU_2PLUS1', IT: 'EU_2PLUS1', ES: 'EU_2PLUS1', PT: 'EU_2PLUS1', GR: 'EU_2PLUS1',
  SE: 'EU_2PLUS1', NO: 'EU_2PLUS1', DK: 'EU_2PLUS1', FI: 'EU_2PLUS1', IS: 'EU_2PLUS1',
  PL: 'EU_2PLUS1', CZ: 'EU_2PLUS1', SK: 'EU_2PLUS1', HU: 'EU_2PLUS1', SI: 'EU_2PLUS1',
  EE: 'EU_2PLUS1', LV: 'EU_2PLUS1', LT: 'EU_2PLUS1', MT: 'EU_2PLUS1',
  AZ: 'CIS_TURKIC', KZ: 'CIS_TURKIC', UZ: 'CIS_TURKIC', KG: 'CIS_TURKIC', TM: 'CIS_TURKIC',
  GE: 'CIS_TURKIC', RU: 'CIS_TURKIC', UA: 'CIS_TURKIC', BY: 'CIS_TURKIC', AM: 'CIS_TURKIC', TJ: 'CIS_TURKIC',
  AU: 'AU_NIP', NZ: 'AU_NIP',
};

export function getVaccineMilestonesForCountry(countryCode?: string | null): VaccineMilestoneItem[] {
  if (!countryCode || typeof countryCode !== 'string') return VACCINE_MILESTONES;
  const clean = countryCode.trim().toUpperCase();
  const protoKey = COUNTRY_TO_NOTIFICATION_PROTOCOL[clean] || 'TR';
  return VACCINE_MILESTONES_BY_PROTOCOL[protoKey] || VACCINE_MILESTONES;
}

// Wonder Weeks (Büyüme Sıçraması / Atak Haftaları - Doğum gününden sonraki haftalar)
export const LEAP_WEEKS = [
  { week: 5, title: '1. Sıçrama (Değişen Duyular)', titleEn: 'Leap 1 (Changing Sensations)', titleDe: '1. Sprung (Sinneseindrücke)' },
  { week: 8, title: '2. Sıçrama (Oluşumlar & Desenler)', titleEn: 'Leap 2 (Patterns)', titleDe: '2. Sprung (Muster & Strukturen)' },
  { week: 12, title: '3. Sıçrama (Yumuşak Geçişler)', titleEn: 'Leap 3 (Smooth Transitions)', titleDe: '3. Sprung (Sanfte Übergänge)' },
  { week: 19, title: '4. Sıçrama (4. Ay Uyku Gerilemesi)', titleEn: 'Leap 4 (Events & 4-Month Sleep Regression)', titleDe: '4. Sprung (Ereignisse & 4-Monats-Schlafregression)' },
  { week: 26, title: '5. Sıçrama (İlişkiler Dünyası)', titleEn: 'Leap 5 (Relationships)', titleDe: '5. Sprung (Zusammenhänge & Distanz)' },
  { week: 37, title: '6. Sıçrama (Kategoriler)', titleEn: 'Leap 6 (Categories)', titleDe: '6. Sprung (Kategorien)' },
  { week: 46, title: '7. Sıçrama (Dizilimler)', titleEn: 'Leap 7 (Sequences)', titleDe: '7. Sprung (Reihenfolgen)' },
  { week: 55, title: '8. Sıçrama (Programlar)', titleEn: 'Leap 8 (Programs)', titleDe: '8. Sprung (Programme)' },
  { week: 64, title: '9. Sıçrama (İlkeler)', titleEn: 'Leap 9 (Principles)', titleDe: '9. Sprung (Prinzipien)' },
  { week: 75, title: '10. Sıçrama (Sistemler)', titleEn: 'Leap 10 (Systems)', titleDe: '10. Sprung (Systeme)' },
];

/**
 * Verilen gün, yaş grubu ve dil için deterministik ve ardışık tekrarsız akşam bildirimi varyantını seçer.
 * Not: dayOffset === 0 (veya ilk planlanan akşam) geriye dönük birim test uyumluluğu ve ilk karşılama
 * netliği için v01_peaceful_checkin ("🌙 {babyName} mışıl mışıl uyudu mu?") ile başlar, sonraki her gün
 * yaşa ve hafta sonuna uygun farklı bir rehberlik varyantına döner.
 */
export function selectRoutineSleepVariant(
  targetDay: Date,
  dayOffset: number,
  ageBracket: BabyAgeBracket,
  lastVariantId: string | null
): { variant: RoutineNotificationVariant; variantIndex: number } {
  const isWeekend = targetDay.getDay() === 0 || targetDay.getDay() === 6;
  const eligible = ROUTINE_SLEEP_VARIANTS.filter(
    (v) => v.ageBrackets.includes(ageBracket) && (!v.weekendOnly || isWeekend)
  );
  const pool = eligible.length > 0 ? eligible : ROUTINE_SLEEP_VARIANTS;

  if (dayOffset === 0 && lastVariantId === null) {
    const first = pool[0];
    return { variant: first, variantIndex: ROUTINE_SLEEP_VARIANTS.indexOf(first) };
  }

  // Hafta sonuysa ve dün hafta sonu varyantı gönderilmediyse hafta sonu özel varyantını önceliklendir
  if (isWeekend) {
    const wkVar = pool.find((v) => v.weekendOnly && v.id !== lastVariantId);
    if (wkVar) {
      return { variant: wkVar, variantIndex: ROUTINE_SLEEP_VARIANTS.indexOf(wkVar) };
    }
  }

  const nonWeekendPool = pool.filter((v) => !v.weekendOnly);
  const activePool = nonWeekendPool.length > 0 ? nonWeekendPool : pool;
  let candidateIdx = dayOffset % activePool.length;
  let candidate = activePool[candidateIdx];
  if (candidate.id === lastVariantId && activePool.length > 1) {
    candidateIdx = (candidateIdx + 1) % activePool.length;
    candidate = activePool[candidateIdx];
  }
  return { variant: candidate, variantIndex: ROUTINE_SLEEP_VARIANTS.indexOf(candidate) };
}

/**
 * 14 Günlük Kayan Pencere (Sliding Window), Çakışma Önleyici (Deduplication),
 * Canlı Uyku Farkındalığı (`isLiveSleepingToday`), Tamamlanmış Aşı Filtresi (`completedVaccineMonths`)
 * ve Yaşa/Güne Duyarlı 10'lu Rotasyon ile bildirim planı üretir.
 * Saf matematiksel fonksiyondur, kolayca test edilebilir.
 */
export function buildCareNotificationPlan(
  baby: BabyProfileData,
  settings: NotificationSettings,
  referenceDate: Date = new Date(),
  windowDays: number = 14
): CareNotificationPlanItem[] {
  const items: CareNotificationPlanItem[] = [];
  const lang = normalizeCareLang(baby.lang || settings.lang);
  const defaultBabyName = lang === 'de' ? 'Dein Baby' : (lang === 'en' ? 'Your Baby' : 'Bebeğiniz');
  const rawName = baby.babyName && baby.babyName.trim();
  const babyName = rawName && !GENERIC_BABY_NAMES.has(rawName) ? rawName : defaultBabyName;
  const completedMonthsSet = new Set<number>(
    Array.isArray(baby.completedVaccineMonths) ? baby.completedVaccineMonths : []
  );

  // Doğum tarihi kontrolü
  let birthDate: Date | null = null;
  if (baby.babyBdate) {
    const parsed = new Date(baby.babyBdate);
    if (!isNaN(parsed.getTime()) && parsed.getTime() <= referenceDate.getTime()) {
      birthDate = parsed;
    }
  }

  const windowStart = new Date(referenceDate);
  const windowEnd = new Date(referenceDate);
  windowEnd.setDate(windowEnd.getDate() + windowDays);

  // Gün gün gruplandırma haritası (YYYY-MM-DD -> item)
  const dayPlanMap = new Map<string, CareNotificationPlanItem>();

  const formatDateKey = (d: Date): string => {
    const year = d.getFullYear();
    const month = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  };

  const refDateKey = formatDateKey(referenceDate);

  // 1. AŞI BİLDİRİMLERİ (Öncelik: 1 - En Yüksek)
  if (settings.vaccineEnabled && birthDate) {
    const defaultCountryByLang = lang === 'de' ? 'DE' : 'TR';
    const rawCountry = (baby.vaccineCountry || settings.vaccineCountry || defaultCountryByLang).trim().toUpperCase();
    const isTrClinic = rawCountry === 'TR' || rawCountry === 'CY';
    const activeMilestones = getVaccineMilestonesForCountry(rawCountry);
    for (const v of activeMilestones) {
      // Ebeveyn bu ayın aşısını aşı defterinde "Tamamlandı" işaretlediyse gereksiz bildirim gönderme
      if (completedMonthsSet.has(v.month)) {
        continue;
      }

      const milestoneDate = new Date(birthDate.getTime() + v.day * 24 * 60 * 60 * 1000);

      // 3 Gün Önce Hatırlatıcı (Sabah 10:30)
      const notify3DaysBefore = new Date(milestoneDate);
      notify3DaysBefore.setDate(notify3DaysBefore.getDate() - 3);
      notify3DaysBefore.setHours(10, 30, 0, 0);

      if (notify3DaysBefore >= windowStart && notify3DaysBefore <= windowEnd) {
        const key = formatDateKey(notify3DaysBefore);
        dayPlanMap.set(key, {
          id: `vaccine-3d-${v.month}m-${key}`,
          date: notify3DaysBefore,
          title:
            lang === 'de'
              ? `💉 Impftermin für ${babyName} steht bevor`
              : lang === 'en'
                ? `💉 Upcoming Vaccine Time for ${babyName}`
                : `💉 ${babyName} için Aşı Zamanı Yaklaşıyor`,
          body:
            lang === 'de'
              ? `Denke daran, den Kinderarzttermin für die Impfungen im ${v.month}. Monat zu prüfen. Mışıl begleitet euch jederzeit.`
              : lang === 'en'
                ? `Don't forget to check your pediatric appointment for Month ${v.month} immunizations. Mışıl Baby is right by your side.`
                : isTrClinic
                  ? `${v.month}. ay aşıları için aile sağlığı merkezinden randevunuzu kontrol etmeyi unutmayın. Mışıl her an yanınızda.`
                  : `${v.month}. ay aşıları için çocuk doktorunuzdan veya kliniğinizden randevunuzu kontrol etmeyi unutmayın. Mışıl her an yanınızda.`,
          type: 'VACCINE',
          priority: 1,
        });
      }

      // 1 Gün Önce Hatırlatıcı (Sabah 10:30)
      const notify1DayBefore = new Date(milestoneDate);
      notify1DayBefore.setDate(notify1DayBefore.getDate() - 1);
      notify1DayBefore.setHours(10, 30, 0, 0);

      if (notify1DayBefore >= windowStart && notify1DayBefore <= windowEnd) {
        const key = formatDateKey(notify1DayBefore);
        const vLabel = lang === 'de' ? (v.labelDe || v.labelEn) : (lang === 'en' ? v.labelEn : v.label);
        dayPlanMap.set(key, {
          id: `vaccine-1d-${v.month}m-${key}`,
          date: notify1DayBefore,
          title:
            lang === 'de'
              ? `💉 Morgen ist Impftag für ${babyName}`
              : lang === 'en'
                ? `💉 Tomorrow is Vaccine Day for ${babyName}`
                : `💉 Yarın ${babyName} için Aşı Günü`,
          body:
            lang === 'de'
              ? `Zeit für: ${vLabel}. Falls ${babyName} danach unruhig ist, stehen die beruhigenden Mutterleibs- und Sch-Sch-Klänge bereit.`
              : lang === 'en'
                ? `It's time for ${vLabel}. If your baby feels fussy after the visit, Mışıl Baby's soothing womb and shushing sounds are ready.`
                : `${vLabel} zamanı geldi. Aşı sonrası huzursuzluk olursa Mışıl'ın sakinleştirici pışpışlama sesleri hazır.`,
          type: 'VACCINE',
          priority: 1,
        });
      }
    }
  }

  // 2. BÜYÜME SIÇRAMASI / ATAK HAFTASI BİLDİRİMLERİ (Öncelik: 2)
  if (settings.leapWeeksEnabled && birthDate) {
    for (const leap of LEAP_WEEKS) {
      const leapStartDate = new Date(birthDate.getTime() + leap.week * 7 * 24 * 60 * 60 * 1000);
      leapStartDate.setHours(10, 30, 0, 0);

      if (leapStartDate >= windowStart && leapStartDate <= windowEnd) {
        const key = formatDateKey(leapStartDate);
        const leapTitle = lang === 'de' ? (leap.titleDe || leap.titleEn) : (lang === 'en' ? leap.titleEn : leap.title);
        // O günde aşı bildirimi yoksa sıçrama bildirimi yerleşir
        if (!dayPlanMap.has(key)) {
          dayPlanMap.set(key, {
            id: `leap-${leap.week}w-${key}`,
            date: leapStartDate,
            title:
              lang === 'de'
                ? `⚡ Woche ${leap.week}: Entwicklungssprung bei ${babyName}`
                : lang === 'en'
                  ? `⚡ Week ${leap.week} Wonder Leap for ${babyName}`
                  : `⚡ ${babyName} için ${leap.week}. Hafta Büyüme Sıçraması`,
            body:
              lang === 'de'
                ? `${leapTitle} hat begonnen! Mehr Nähebedürfnis und kürzere Schläfchen sind jetzt völlig normal. Unsere Beruhigungsklänge helfen euch.`
                : lang === 'en'
                  ? `${leapTitle} has begun! Extra fussiness and shorter naps are completely normal right now. Our calming sounds are here to help.`
                  : `${leapTitle} dönemi başladı! Bu günlerde uyku direnci ve huysuzluk çok normaldir. Sakinleştirici seslerimizle yanındayız.`,
            type: 'LEAP',
            priority: 2,
          });
        }
      }
    }
  }

  // 3. AKŞAM RUTİN & YAŞA/GÜNE DUYARLI ROTASYONLU REHBERLİK BİLDİRİMİ (Öncelik: 3)
  if (settings.routineSleepEnabled) {
    const rawTime = String(settings.routineTime || '20:30').trim();
    const timeMatch = /^(\d{1,2}):(\d{2})$/.exec(rawTime);
    const parsedHour = timeMatch ? parseInt(timeMatch[1], 10) : NaN;
    const parsedMinute = timeMatch ? parseInt(timeMatch[2], 10) : NaN;
    const isValidTime =
      Number.isInteger(parsedHour) &&
      Number.isInteger(parsedMinute) &&
      parsedHour >= 0 &&
      parsedHour <= 23 &&
      parsedMinute >= 0 &&
      parsedMinute <= 59;
    const routineHour = isValidTime ? parsedHour : 20;
    const routineMinute = isValidTime ? parsedMinute : 30;
    const freqMode: RoutineFrequencyMode = settings.routineFrequency === 'smart_4d' ? 'smart_4d' : 'daily';

    let lastVariantId: string | null = null;
    let routineScheduledCounter = 0;

    for (let dayOffset = 0; dayOffset < windowDays; dayOffset++) {
      const targetDay = new Date(referenceDate);
      targetDay.setDate(targetDay.getDate() + dayOffset);
      targetDay.setHours(routineHour, routineMinute, 0, 0);

      // Geçmiş saatleri atla
      if (targetDay <= referenceDate) continue;

      const key = formatDateKey(targetDay);

      // Canlı Uyku Farkındalığı: Bebek bu akşam zaten Canlı Uyku sayacındaysa bu akşamın "Uyudu mu?" bildirimini atla
      if (baby.isLiveSleepingToday && key === refDateKey) {
        continue;
      }

      // Akıllı Tempo ('smart_4d'): Haftada ~4 gün (her 3. günü dinlenme günü bırakır: dayOffset % 3 === 2 atlanır)
      if (freqMode === 'smart_4d' && dayOffset % 3 === 2) {
        continue;
      }

      // O günde aşı ya da atak bildirimi yoksa yaşa/güne özel rotasyonlu bildirim yerleşir
      if (!dayPlanMap.has(key)) {
        const ageBracket = resolveBabyAgeBracket(birthDate, targetDay);
        const { variant, variantIndex } = selectRoutineSleepVariant(
          targetDay,
          routineScheduledCounter,
          ageBracket,
          lastVariantId
        );
        lastVariantId = variant.id;
        routineScheduledCounter++;

        dayPlanMap.set(key, {
          id: `routine-sleep-${key}`,
          date: targetDay,
          title: variant.title[lang](babyName),
          body: variant.body[lang](babyName),
          type: 'ROUTINE_SLEEP',
          priority: 3,
          variantIndex,
          ageBracket,
        });
      }
    }
  }

  // Tarihe göre sırala
  for (const item of dayPlanMap.values()) {
    items.push(item);
  }
  items.sort((a, b) => a.date.getTime() - b.date.getTime());

  // Güvenlik tavanı: iOS 64 limitine yaklaşmamak için maksimum windowDays kadar bildirim döner
  return items.slice(0, windowDays);
}

/**
 * AsyncStorage üzerinden bildirim ayarlarını okur.
 */
export async function getStoredNotificationSettings(): Promise<NotificationSettings> {
  try {
    const raw = await AsyncStorage.getItem(STORAGE_KEY_NOTIFICATION_SETTINGS);
    if (raw) {
      return { ...DEFAULT_NOTIFICATION_SETTINGS, ...JSON.parse(raw) };
    }
  } catch (err) {
    console.warn('[CareNotification] Settings okunamadı:', err);
  }
  return DEFAULT_NOTIFICATION_SETTINGS;
}

/**
 * Bildirim ayarlarını kaydeder.
 */
export async function saveStoredNotificationSettings(
  settings: Partial<NotificationSettings>
): Promise<NotificationSettings> {
  const current = await getStoredNotificationSettings();
  const updated = { ...current, ...settings };
  try {
    await AsyncStorage.setItem(STORAGE_KEY_NOTIFICATION_SETTINGS, JSON.stringify(updated));
  } catch (err) {
    console.warn('[CareNotification] Settings kaydedilemedi:', err);
  }
  return updated;
}

/**
 * 14 Günlük Kayan Pencere Bildirimlerini OS Takvimine Senkronize Eder.
 * Eski planlanmış care bildirimlerini temizler ve yeni listeyi rezerve eder.
 */
export function syncCareNotifications(
  baby: BabyProfileData,
  customSettings?: NotificationSettings
): Promise<{ scheduledCount: number; scheduledItems: CareNotificationPlanItem[] }> {
  if (Platform.OS === 'web') {
    return Promise.resolve({ scheduledCount: 0, scheduledItems: [] });
  }

  const myGen = ++careSyncGeneration;

  return enqueueCareSerialized(async () => {
    try {
      if (myGen !== careSyncGeneration) {
        return { scheduledCount: 0, scheduledItems: [] };
      }

      const settings = customSettings || (await getStoredNotificationSettings());
      if (myGen !== careSyncGeneration) {
        return { scheduledCount: 0, scheduledItems: [] };
      }

      const plan = buildCareNotificationPlan(baby, settings, new Date(), CARE_WINDOW_DAYS);

      // Bildirim izinlerini kontrol et
      const { status: existingStatus } = await Notifications.getPermissionsAsync();
      let finalStatus = existingStatus;
      if (existingStatus !== 'granted') {
        const { status } = await Notifications.requestPermissionsAsync();
        finalStatus = status;
      }

      if (myGen !== careSyncGeneration || finalStatus !== 'granted') {
        return { scheduledCount: 0, scheduledItems: [] };
      }

      // Mevcut planlanmış bildirimleri listele ve sadece MISIL_CARE_NOTIFICATION olanları iptal et
      const scheduled = await Notifications.getAllScheduledNotificationsAsync();
      if (myGen !== careSyncGeneration) {
        return { scheduledCount: 0, scheduledItems: [] };
      }

      for (const notif of scheduled) {
        const data = notif.content.data as any;
        if (data && data.isMishilCareNotification) {
          await Notifications.cancelScheduledNotificationAsync(notif.identifier).catch(() => {});
        }
      }

      if (myGen !== careSyncGeneration) {
        return { scheduledCount: 0, scheduledItems: [] };
      }

      // Yeni planı OS kuyruğuna rezerve et; araya yeni sync/iptal girerse kısmen eklenenleri geri al
      const createdIds: string[] = [];
      let count = 0;
      for (const item of plan) {
        if (myGen !== careSyncGeneration) {
          for (const createdId of createdIds) {
            await Notifications.cancelScheduledNotificationAsync(createdId).catch(() => {});
          }
          return { scheduledCount: 0, scheduledItems: [] };
        }
        try {
          const newId = await Notifications.scheduleNotificationAsync({
            content: {
              title: item.title,
              body: item.body,
              sound: true,
              data: {
                isMishilCareNotification: true,
                careType: item.type,
                careId: item.id,
                variantIndex: item.variantIndex,
              },
            },
            trigger: {
              type: Notifications.SchedulableTriggerInputTypes.DATE,
              date: item.date,
            },
          });
          if (newId) createdIds.push(newId);
          count++;
        } catch (scheduleErr) {
          console.warn(`[CareNotification] Planlanamadı (${item.id}):`, scheduleErr);
        }
      }

      if (myGen !== careSyncGeneration) {
        for (const createdId of createdIds) {
          await Notifications.cancelScheduledNotificationAsync(createdId).catch(() => {});
        }
        return { scheduledCount: 0, scheduledItems: [] };
      }

      return { scheduledCount: count, scheduledItems: plan };
    } catch (err) {
      console.warn('[CareNotification] syncCareNotifications hatası:', err);
      return { scheduledCount: 0, scheduledItems: [] };
    }
  });
}

/**
 * Bildirim izinlerini kontrol eder ve gerekirse kullanıcıdan ister.
 */
export async function requestNotificationPermissions(): Promise<boolean> {
  if (Platform.OS === 'web') return false;
  try {
    const { status: existingStatus } = await Notifications.getPermissionsAsync();
    let finalStatus = existingStatus;
    if (existingStatus !== 'granted') {
      const { status } = await Notifications.requestPermissionsAsync();
      finalStatus = status;
    }
    return finalStatus === 'granted';
  } catch (err) {
    console.warn('[CareNotification] requestNotificationPermissions hatası:', err);
    return false;
  }
}

/**
 * Abonelik sona erdiğinde veya kilitli Hard Paywall durumunda bekleyen Mışıl bakım, MışılSpot ve VIP evrensel bildirimlerini temizler.
 */
export function cancelAllCareNotifications(): Promise<void> {
  if (Platform.OS === 'web') return Promise.resolve();
  const myGen = ++careSyncGeneration;
  // Evrensel VIP nesil kilidini senkron artır ki eşzamanlı devam eden VIP sync anında superseded olsun
  const universalCancelPromise = cancelAllUniversalNotifications('vip_expired', { vipOnly: true });

  return enqueueCareSerialized(async () => {
    try {
      const scheduled = await Notifications.getAllScheduledNotificationsAsync();
      for (const notif of scheduled) {
        const data = notif.content?.data as any;
        if (data && (data.isMishilCareNotification || data.isMishilSweetSpotNotification)) {
          await Notifications.cancelScheduledNotificationAsync(notif.identifier).catch(() => {});
        }
      }
      await universalCancelPromise;
      if (myGen !== careSyncGeneration) {
        return;
      }
    } catch (err) {
      console.warn('[CareNotification] cancelAllCareNotifications hatası:', err);
    }
  });
}

export const STORAGE_KEY_CAMPAIGN_PUSH_PREFIX = '@mishil_campaign_push_done_';
export const STORAGE_KEY_CAMPAIGN_TAP_PREFIX = '@mishil_campaign_tap_handled_';
export const CAMPAIGN_NOTIFICATION_CHANNEL_ID = 'mishil-campaign-alerts';

export type CampaignCtaAction = 'family_invite' | 'satisfaction_vote' | 'dismiss_only';

let isNotificationHandlerConfigured = false;
let isAndroidCampaignChannelConfigured = false;
let inFlightAndroidChannelPromise: Promise<boolean> | null = null;
const inFlightCampaignPushIds = new Set<string>();
const inMemoryHandledCampaignTapKeys = new Set<string>();
const inFlightCampaignTapKeys = new Set<string>();

export function normalizeCampaignCtaAction(raw?: string | null): CampaignCtaAction {
  const clean = String(raw || '').trim().toLowerCase();
  if (clean === 'family_invite' || clean === 'dismiss_only' || clean === 'satisfaction_vote') {
    return clean;
  }
  return 'satisfaction_vote';
}

export function extractCampaignTapFromResponse(response: any): {
  dedupKey: string;
  pulseId: string;
  ctaAction: CampaignCtaAction;
} | null {
  try {
    const req = response?.notification?.request;
    const data = req?.content?.data;
    if (!data || data.isMishilCampaignNotification !== true) return null;
    const pulseId = String(data.pulseId || '').trim();
    if (!pulseId) return null;
    const notifId = String(req?.identifier || '').trim();
    const actionId = String(response?.actionIdentifier || 'default').trim();
    const dedupKey = notifId ? `${pulseId}_${notifId}_${actionId}` : pulseId;
    return {
      dedupKey,
      pulseId,
      ctaAction: normalizeCampaignCtaAction(data.ctaAction || data.cta_action),
    };
  } catch {
    return null;
  }
}

/**
 * Kampanya bildirimi tıklamasının daha önce işlenip işlenmediğini senkron in-flight kilidi +
 * AsyncStorage kontrolüyle doğrular. Not: Kalıcı AsyncStorage kaydını hemen YAZMAZ;
 * yalnızca WebView ACK (`CAMPAIGN_TAP_ACK`) döndüğünde `markCampaignNotificationTapAcked` ile yazılır.
 */
export async function claimCampaignNotificationTapIfUnhandled(response: any): Promise<{
  shouldHandle: boolean;
  dedupKey?: string;
  pulseId?: string;
  ctaAction?: CampaignCtaAction;
  reason?: string;
}> {
  const parsed = extractCampaignTapFromResponse(response);
  if (!parsed) {
    return { shouldHandle: false, reason: 'not_campaign_notification' };
  }
  const { dedupKey, pulseId, ctaAction } = parsed;
  if (
    inMemoryHandledCampaignTapKeys.has(dedupKey) ||
    inMemoryHandledCampaignTapKeys.has(pulseId) ||
    inFlightCampaignTapKeys.has(dedupKey) ||
    inFlightCampaignTapKeys.has(pulseId)
  ) {
    return { shouldHandle: false, dedupKey, pulseId, ctaAction, reason: 'duplicate_in_memory' };
  }
  inFlightCampaignTapKeys.add(dedupKey);
  inFlightCampaignTapKeys.add(pulseId);
  try {
    const [byKey, byPulse] = await Promise.all([
      AsyncStorage.getItem(`${STORAGE_KEY_CAMPAIGN_TAP_PREFIX}${dedupKey}`),
      AsyncStorage.getItem(`${STORAGE_KEY_CAMPAIGN_TAP_PREFIX}${pulseId}`),
    ]);
    if (byKey === '1' || byPulse === '1') {
      inMemoryHandledCampaignTapKeys.add(dedupKey);
      inMemoryHandledCampaignTapKeys.add(pulseId);
      return { shouldHandle: false, dedupKey, pulseId, ctaAction, reason: 'already_persisted' };
    }
    inMemoryHandledCampaignTapKeys.add(dedupKey);
    inMemoryHandledCampaignTapKeys.add(pulseId);
    return { shouldHandle: true, dedupKey, pulseId, ctaAction };
  } catch {
    inMemoryHandledCampaignTapKeys.add(dedupKey);
    inMemoryHandledCampaignTapKeys.add(pulseId);
    return { shouldHandle: true, dedupKey, pulseId, ctaAction };
  } finally {
    inFlightCampaignTapKeys.delete(dedupKey);
    inFlightCampaignTapKeys.delete(pulseId);
  }
}

export async function markCampaignNotificationTapAcked(
  pulseId: string,
  dedupKey?: string
): Promise<void> {
  const cleanPulse = String(pulseId || '').trim();
  const cleanKey = String(dedupKey || cleanPulse).trim();
  if (!cleanPulse) return;
  inMemoryHandledCampaignTapKeys.add(cleanPulse);
  if (cleanKey) inMemoryHandledCampaignTapKeys.add(cleanKey);
  try {
    await AsyncStorage.setItem(`${STORAGE_KEY_CAMPAIGN_TAP_PREFIX}${cleanPulse}`, '1');
    if (cleanKey && cleanKey !== cleanPulse) {
      await AsyncStorage.setItem(`${STORAGE_KEY_CAMPAIGN_TAP_PREFIX}${cleanKey}`, '1');
    }
  } catch {}
  try {
    if (typeof (Notifications as any).clearLastNotificationResponseAsync === 'function') {
      await (Notifications as any).clearLastNotificationResponseAsync();
    }
  } catch {}
}

/**
 * Uygulama ön plandayken (foreground) gelen bildirimlerin iOS ve Android'de
 * üstten sesli heads-up banner olarak düşmesini sağlar.
 * Not: Birim testlerde expo-notifications mock'u `{}` olabildiği için typeof guard kullanılır.
 */
export function ensureCampaignNotificationHandlerConfigured(): boolean {
  if (Platform.OS === 'web') return false;
  if (isNotificationHandlerConfigured) return true;
  try {
    if (typeof Notifications.setNotificationHandler === 'function') {
      Notifications.setNotificationHandler({
        handleNotification: async () => ({
          shouldShowAlert: true,
          shouldShowBanner: true,
          shouldShowList: true,
          shouldPlaySound: true,
          shouldSetBadge: false,
        }),
      });
      isNotificationHandlerConfigured = true;
      return true;
    }
  } catch (err) {
    console.warn('[CareNotification] setNotificationHandler hatası:', err);
  }
  return false;
}

/**
 * Android 8+ (API 26–36) için yüksek öncelikli (heads-up banner) kampanya bildirim kanalını oluşturur.
 */
export async function ensureAndroidCampaignChannelConfigured(): Promise<boolean> {
  if (Platform.OS !== 'android') return false;
  if (isAndroidCampaignChannelConfigured) return true;
  if (inFlightAndroidChannelPromise) return inFlightAndroidChannelPromise;
  inFlightAndroidChannelPromise = (async () => {
    try {
      if (typeof Notifications.setNotificationChannelAsync === 'function') {
        const maxImp = (Notifications as any).AndroidImportance?.MAX ?? 5;
        const pubVis = (Notifications as any).AndroidNotificationVisibility?.PUBLIC ?? 1;
        await Notifications.setNotificationChannelAsync(CAMPAIGN_NOTIFICATION_CHANNEL_ID, {
          name: 'Mışıl Duyuru & Kampanyalar',
          importance: maxImp,
          vibrationPattern: [0, 250, 250, 250],
          sound: 'default',
          lockscreenVisibility: pubVis,
        });
        isAndroidCampaignChannelConfigured = true;
        return true;
      }
    } catch (err) {
      console.warn('[CareNotification] setNotificationChannelAsync hatası:', err);
    } finally {
      inFlightAndroidChannelPromise = null;
    }
    return false;
  })();
  return inFlightAndroidChannelPromise;
}

export function __resetCampaignNotificationEngineForTests(): void {
  isNotificationHandlerConfigured = false;
  isAndroidCampaignChannelConfigured = false;
  inFlightAndroidChannelPromise = null;
  inFlightCampaignPushIds.clear();
  inMemoryHandledCampaignTapKeys.clear();
  inFlightCampaignTapKeys.clear();
}

/**
 * Kurucu Kokpitinden ('push' veya 'popup_and_push' kategorisiyle) gönderilen
 * anlık bildirimleri tekilleştirerek (pulseId bazlı) cihazın native bildirim çubuğuna düşürür.
 */
export async function triggerImmediateCampaignNotification(params: {
  pulseId: string;
  title: string;
  body: string;
  ctaAction?: CampaignCtaAction | string;
}): Promise<{ triggered: boolean; reason?: string }> {
  if (Platform.OS === 'web') {
    return { triggered: false, reason: 'web_platform' };
  }
  const cleanId = String(params?.pulseId || '').trim();
  const cleanTitle = String(params?.title || 'Mışıl Baby').trim();
  const cleanBody = String(params?.body || '').trim();
  const cleanCta = normalizeCampaignCtaAction(params?.ctaAction);
  if (!cleanId) {
    return { triggered: false, reason: 'missing_pulse_id' };
  }
  if (inFlightCampaignPushIds.has(cleanId)) {
    return { triggered: false, reason: 'already_triggered' };
  }
  inFlightCampaignPushIds.add(cleanId);
  const dedupKey = `${STORAGE_KEY_CAMPAIGN_PUSH_PREFIX}${cleanId}`;
  try {
    ensureCampaignNotificationHandlerConfigured();
    const alreadyDone = await AsyncStorage.getItem(dedupKey);
    if (alreadyDone === '1') {
      return { triggered: false, reason: 'already_triggered' };
    }
    const { status: existingStatus } = await Notifications.getPermissionsAsync();
    let finalStatus = existingStatus;
    if (existingStatus !== 'granted') {
      const { status } = await Notifications.requestPermissionsAsync();
      finalStatus = status;
    }
    if (finalStatus !== 'granted') {
      return { triggered: false, reason: 'permission_denied' };
    }
    if (Platform.OS === 'android') {
      await ensureAndroidCampaignChannelConfigured();
    }
    const contentPayload: Record<string, any> = {
      title: cleanTitle,
      body: cleanBody,
      sound: true,
      data: {
        isMishilCampaignNotification: true,
        pulseId: cleanId,
        ctaAction: cleanCta,
      },
    };
    if (Platform.OS === 'android') {
      contentPayload.channelId = CAMPAIGN_NOTIFICATION_CHANNEL_ID;
    }
    await Notifications.scheduleNotificationAsync({
      content: contentPayload as any,
      trigger: null,
    });
    await AsyncStorage.setItem(dedupKey, '1');
    return { triggered: true };
  } catch (err) {
    console.warn('[CareNotification] triggerImmediateCampaignNotification hatası:', err);
    return { triggered: false, reason: 'schedule_error' };
  } finally {
    inFlightCampaignPushIds.delete(cleanId);
  }
}

