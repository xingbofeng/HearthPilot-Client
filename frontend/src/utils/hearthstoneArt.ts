const HEARTHSTONE_ART_CDN = 'https://art.hearthstonejson.com/v1';

export const DEFAULT_HERO_CARD_BY_CLASS: Record<string, string> = {
  WARRIOR: 'HERO_01',
  SHAMAN: 'HERO_02',
  ROGUE: 'HERO_03',
  PALADIN: 'HERO_04',
  HUNTER: 'HERO_05',
  DRUID: 'HERO_06',
  WARLOCK: 'HERO_07',
  MAGE: 'HERO_08',
  PRIEST: 'HERO_09',
  DEMONHUNTER: 'HERO_10',
  DEATHKNIGHT: 'HERO_11',
};

export const DEFAULT_HERO_POWER_BY_CLASS: Record<string, string> = {
  WARRIOR: 'CS2_102',
  SHAMAN: 'CS2_049',
  ROGUE: 'CS2_083b',
  PALADIN: 'CS2_101',
  HUNTER: 'DS1h_292',
  DRUID: 'CS2_017',
  WARLOCK: 'CS2_056',
  MAGE: 'CS2_034',
  PRIEST: 'CS1h_001',
  DEMONHUNTER: 'HERO_10bp',
  DEATHKNIGHT: 'HERO_11bp',
};

/**
 * Checks whether a card ID looks like a valid Hearthstone card identifier
 * (excluding internal unknown placeholders like `DBF_12345`).
 */
export function isValidHearthstoneCardId(cardId: string | null | undefined): boolean {
  const id = String(cardId || '').trim();
  if (!id || id.startsWith('DBF_')) return false;
  return /^[A-Za-z0-9_]+$/.test(id);
}

/**
 * Resolves a valid hero portrait card ID, falling back to the canonical class hero
 * (`HERO_01`..`HERO_11`) when a step snapshot omits the hero skin card ID.
 */
export function resolveHeroArtCardId(
  cardId: string | null | undefined,
  heroClass?: string | null,
): string {
  if (isValidHearthstoneCardId(cardId)) {
    return String(cardId).trim();
  }
  const cls = String(heroClass || '').trim().toUpperCase();
  return DEFAULT_HERO_CARD_BY_CLASS[cls] || 'HERO_08';
}

/**
 * Resolves a valid hero power card ID, falling back to the canonical class hero power.
 */
export function resolveHeroPowerArtCardId(
  cardId: string | null | undefined,
  heroClass?: string | null,
): string {
  if (isValidHearthstoneCardId(cardId)) {
    return String(cardId).trim();
  }
  const cls = String(heroClass || '').trim().toUpperCase();
  return DEFAULT_HERO_POWER_BY_CLASS[cls] || 'CS2_034';
}

function isCosmeticCoinArtId(cardId: string): boolean {
  const id = cardId.trim();
  return id !== 'GAME_005' && (/^[A-Z0-9]+_COIN\d*[A-Z]?$/i.test(id) || /^COIN_/i.test(id));
}

/**
 * Ordered fallback URLs for full square/portrait 256x card artwork (used on 3D minion
 * tokens, hero arches, weapon medallions, and hero powers).
 */
export function getCardPortraitUrls(cardId: string | null | undefined): string[] {
  if (!isValidHearthstoneCardId(cardId)) return [];
  const raw = String(cardId).trim();
  const encoded = encodeURIComponent(raw);
  const urls = [
    `${HEARTHSTONE_ART_CDN}/256x/${encoded}.webp`,
    `${HEARTHSTONE_ART_CDN}/256x/${encoded}.png`,
    `${HEARTHSTONE_ART_CDN}/tiles/${encoded}.webp`,
  ];
  if (isCosmeticCoinArtId(raw)) {
    urls.push(`${HEARTHSTONE_ART_CDN}/256x/GAME_005.webp`, `${HEARTHSTONE_ART_CDN}/256x/GAME_005.png`);
  }
  return urls;
}

/**
 * Ordered fallback URLs for the flat horizontal card tile strip shown inside
 * a deck list row (~3 KB WebP first, PNG fallback).
 */
export function getCardTileUrls(cardId: string | null | undefined): string[] {
  if (!isValidHearthstoneCardId(cardId)) return [];
  const raw = String(cardId).trim();
  const encoded = encodeURIComponent(raw);
  const urls = [
    `${HEARTHSTONE_ART_CDN}/tiles/${encoded}.webp`,
    `${HEARTHSTONE_ART_CDN}/tiles/${encoded}.png`,
  ];
  if (isCosmeticCoinArtId(raw)) {
    urls.push(`${HEARTHSTONE_ART_CDN}/tiles/GAME_005.webp`, `${HEARTHSTONE_ART_CDN}/tiles/GAME_005.png`);
  }
  return urls;
}

/**
 * Prepends same-origin `/hs-art/...` proxy URLs when served over HTTP(S) (Vite dev/preview)
 * so WebGL `THREE.TextureLoader` never hits cross-origin `gl.texImage2D` blocks, while keeping
 * direct CDN URLs for packaged Electron (`file:` with `session.webRequest` CORS header).
 */
export function toWebglSafeArtUrls(urls: string[]): string[] {
  if (typeof window === 'undefined') return urls;
  const proto = window.location?.protocol || '';
  if (proto !== 'http:' && proto !== 'https:') {
    return urls;
  }
  const out: string[] = [];
  for (const u of urls) {
    if (u.startsWith(HEARTHSTONE_ART_CDN)) {
      out.push(`/hs-art${u.slice(HEARTHSTONE_ART_CDN.length)}`);
    }
    out.push(u);
  }
  return out;
}

/**
 * Ordered fallback URLs for the full Chinese card render shown on hover or 3D hand cards
 * (Retina 512x zhCN first, then 256x zhCN, then 256x enUS).
 */
export function getCardRenderUrls(cardId: string | null | undefined): string[] {
  if (!isValidHearthstoneCardId(cardId)) return [];
  const encoded = encodeURIComponent(String(cardId).trim());
  return [
    `${HEARTHSTONE_ART_CDN}/render/latest/zhCN/512x/${encoded}.png`,
    `${HEARTHSTONE_ART_CDN}/render/latest/zhCN/256x/${encoded}.png`,
    `${HEARTHSTONE_ART_CDN}/render/latest/enUS/256x/${encoded}.png`,
  ];
}
