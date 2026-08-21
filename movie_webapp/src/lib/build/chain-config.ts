/**
 * Per-chain vocabulary, SQL fragments and panel flags for the dashboard.
 *
 * Port of theater_scraper/dashboard/chain_config.py. Kept structurally
 * identical to it -- same keys, same labels, same panel names -- because the
 * two run side by side during the cutover and their JSON output is diffed.
 *
 * The two chains land in the same tables but their screen-type codes, VIP
 * detection and state values diverge enough that mixing them produces numbers
 * that look comparable and aren't. This module is the one place the builder
 * looks to answer "what does this chain call things, and which panels does its
 * snapshot include?"
 *
 * Cinemex is intentionally reduced: only the panels that don't require a
 * Cinemex-specific vocab table. Panels flip on here as their maps land.
 *
 * `isVipSql` and `nonFilmPrefixes` are inlined into queries rather than passed
 * as bind parameters, so they must never be sourced from user input. Both are
 * compile-time constants in this module.
 */
import type { Chain } from '../types.ts';

export type PanelName =
  | 'screen_type_breakdown'
  | 'language_breakdown'
  | 'genre_breakdown'
  | 'complex_type_breakdown'
  | 'vip_flag'
  | 'rotation_and_new'
  | 'coming_soon'
  | 'departed'
  | 'movie_cards'
  | 'state_table'
  | 'theater_table';

export interface ChainDashboardConfig {
  chain: Chain;
  screenTypeLabels: Record<string, string>;
  languageLabels: Record<string, string>;
  complexTypeLabels: Record<string, string>;
  /**
   * SQL predicate identifying a VIP-brand complex, evaluated against `t.*`
   * (theaters). Null when the concept is not yet mapped for this chain --
   * callers substitute the literal `0` so the SELECT shape stays stable
   * across chains.
   */
  isVipSql: string | null;
  /**
   * Prefix filter for `movies.external_id` rows that are not actually films
   * (food combos, festival accreditations). Empty is honest for a chain whose
   * noise we haven't catalogued.
   */
  nonFilmPrefixes: readonly string[];
  /**
   * Named panel groups this chain's snapshot includes. Absent groups are
   * simply not emitted -- the frontend guards with optional chaining.
   */
  supportedPanels: ReadonlySet<PanelName>;
}

const CINEPOLIS: ChainDashboardConfig = {
  chain: 'cinepolis',
  screenTypeLabels: {
    '2D': '2D',
    // 4DX and IMAX 3D screenings are counted under their experience, so what
    // lands here is 3D in an otherwise ordinary hall.
    '3D': '3D (sala regular)',
    SP: 'Sala Platino',
    SJ: 'Sala Junior',
    XE: 'Macro XE',
    SCREENX: 'ScreenX',
    XESCREENX: 'Macro XE ScreenX',
    LED: 'Sala LED',
    IMAX: 'IMAX',
    '4DX': '4DX',
  },
  languageLabels: {
    ESP: 'Español (doblada)',
    SUB: 'Subtitulada',
    ORIGINAL: 'Idioma original',
  },
  complexTypeLabels: {
    regular: 'Complejos regulares',
    vip: 'Cinépolis VIP',
  },
  // 78 slugs are `cinepolis-vip-*`, plus `vip-city-center-leon` -- a real VIP
  // complex a single-prefix filter would drop into `regular`.
  isVipSql: "(t.external_id LIKE 'cinepolis-vip-%' OR t.external_id LIKE 'vip-%')",
  nonFilmPrefixes: ['menu-tematico-', 'acreditaciones-'],
  supportedPanels: new Set<PanelName>([
    'screen_type_breakdown',
    'language_breakdown',
    'genre_breakdown',
    'complex_type_breakdown',
    'vip_flag',
    'rotation_and_new',
    'coming_soon',
    'departed',
    'movie_cards',
    'state_table',
    'theater_table',
  ]),
};

const CINEMEX: ChainDashboardConfig = {
  chain: 'cinemex',
  screenTypeLabels: {},
  languageLabels: {
    // Cinemex uses the same language codes as Cinépolis so far.
    ESP: 'Español (doblada)',
    SUB: 'Subtitulada',
    ORIGINAL: 'Idioma original',
  },
  complexTypeLabels: {
    regular: 'Cinemex',
    vip: 'CinemexPlatino',
  },
  isVipSql: null,
  nonFilmPrefixes: [],
  supportedPanels: new Set<PanelName>([
    'language_breakdown',
    'movie_cards',
    'state_table',
    'theater_table',
  ]),
};

const BY_NAME: Record<Chain, ChainDashboardConfig> = {
  cinepolis: CINEPOLIS,
  cinemex: CINEMEX,
};

export function getChainConfig(name: Chain): ChainDashboardConfig {
  const cfg = BY_NAME[name];
  if (!cfg) {
    throw new Error(
      `unknown chain '${name}'; expected one of ${Object.keys(BY_NAME).sort().join(', ')}`,
    );
  }
  return cfg;
}

export function supports(cfg: ChainDashboardConfig, panel: PanelName): boolean {
  return cfg.supportedPanels.has(panel);
}

/**
 * Display label for a screen-type code. Unknown codes fall through unchanged
 * so a new brand renders as its raw code rather than breaking the build.
 */
export function screenTypeLabel(cfg: ChainDashboardConfig, key: string): string {
  return cfg.screenTypeLabels[key] ?? key;
}

export function languageLabel(cfg: ChainDashboardConfig, key: string): string {
  return cfg.languageLabels[key] ?? key;
}

export function complexTypeLabel(cfg: ChainDashboardConfig, key: string): string {
  return cfg.complexTypeLabels[key] ?? key;
}
