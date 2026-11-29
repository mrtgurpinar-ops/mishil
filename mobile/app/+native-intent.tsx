/**
 * Expo Router System Deep Link Interceptor (+native-intent)
 *
 * Mışıl Baby tekil WebView mimarisiyle (app/index.tsx -> MishilUnifiedWebView) çalışır.
 * iOS Live Activity (.widgetURL("misilbaby://sleep")) ve Android canlı uyku bildirimi
 * ("misilbaby://sleep") tıklandığında Expo Router'ın "Unmatched Route" hatasına düşmesini
 * veya ikinci bir WebView ekranı açmasını önlemek için tüm özel şema / alt rotalar
 * ana ekrana ('/') normalize edilir; odaklama MishilUnifiedWebView içindeki Linking
 * dinleyicisi tarafından WebView yeniden yüklenmeden yapılır.
 */

export function extractFamilyInviteCodeFromDeepLink(urlOrPath?: string | null): string | null {
  if (!urlOrPath || typeof urlOrPath !== 'string') return null;
  const trimmed = urlOrPath.trim();
  if (!trimmed) return null;

  const isTrustedSchemeOrHost =
    /^misilbaby:\/\//i.test(trimmed) ||
    /^https?:\/\/([a-z0-9-]+\.)*(mishil-production\.up\.railway\.app|misilbaby\.com)(\/|$)/i.test(trimmed) ||
    trimmed.startsWith('/');
  if (!isTrustedSchemeOrHost) return null;

  const queryMatch = trimmed.match(/[?&]code=([A-Za-z0-9-]{4,12})(?:[&#]|$)/i);
  if (queryMatch && queryMatch[1]) {
    const code = queryMatch[1].toUpperCase();
    return code === 'MSL782' ? null : code;
  }

  const invitePathMatch = trimmed.match(/(?:^|\/)invite\/([A-Za-z0-9-]{4,12})(?:[/?#]|$)/i);
  if (invitePathMatch && invitePathMatch[1]) {
    const code = invitePathMatch[1].toUpperCase();
    return code === 'MSL782' ? null : code;
  }

  return null;
}

export function isSleepDeepLink(urlOrPath?: string | null): boolean {
  if (!urlOrPath || typeof urlOrPath !== 'string') return false;
  const trimmed = urlOrPath.trim();
  if (!trimmed) return false;

  const withoutQuery = trimmed.split('#')[0].split('?')[0].replace(/\/+$/, '');
  const lower = withoutQuery.toLowerCase();

  if (
    lower === 'sleep' ||
    lower === '/sleep' ||
    lower === 'misilbaby://sleep' ||
    lower === 'misilbaby:///sleep' ||
    lower === 'nursing' ||
    lower === '/nursing' ||
    lower === 'misilbaby://nursing' ||
    lower === 'misilbaby:///nursing'
  ) {
    return true;
  }

  const schemeMatch = lower.match(/^[a-z][a-z0-9+.-]*:\/\/(.*)$/);
  if (schemeMatch) {
    const remainder = schemeMatch[1].replace(/^\/+/, '');
    if (
      remainder === 'sleep' ||
      remainder.startsWith('sleep/') ||
      remainder === 'nursing' ||
      remainder.startsWith('nursing/')
    ) {
      return true;
    }
  }

  return false;
}

export function redirectSystemPath({
  path,
}: {
  path: string;
  initial: boolean;
}): string {
  try {
    if (!path || typeof path !== 'string') {
      return '/';
    }
    const clean = path.trim();
    if (!clean || clean === '/') {
      return '/';
    }
    // Tekil WebView mimarisinde tüm misilbaby://... ve alt yollar '/' rotasında karşılanır
    return '/';
  } catch {
    return '/';
  }
}
