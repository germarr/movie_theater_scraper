/**
 * Dashboard tuning values. Port of the `# --- dashboard ---` and
 * `# --- movies section ---` fields of theater_scraper/config.py.
 *
 * The env-var names are copied from that file verbatim, including the two
 * that do not match their field name -- `CINEPOLIS_ROTATION_WEEKDAY` and
 * `CINEPOLIS_PREVIEW_LEAD_DAYS` carry no `BILLBOARD_` prefix. Guessing them
 * would produce a builder that silently ignores an override the Python side
 * honours, which during the parallel run reads as a mysterious diff.
 *
 * The scraper-side fields of Config are not needed here.
 */
export interface DashboardConfig {
  /** Baselines compare today against the median of recent complete days. */
  baselineWindowDays: number;
  /**
   * "Typical" band. Robust sigma (1.4826 x MAD) on the first 12 clean days
   * was 2.98% of the median, so +/-5% is roughly +/-1.68 sigma -- the middle
   * ~90% of ordinary days.
   */
  baselineBandPct: number;
  /**
   * A day only counts as a baseline sample if its last scrape landed before
   * this UTC time. Scrape late enough and the API has already dropped that
   * morning's showtimes, which reads as a low day rather than a short one.
   */
  baselineScrapeCutoffUtc: string;
  /** Cards; the rest go in a compact tail table. */
  moviesCardLimit: number;
  /** Per-film sparkline lookback. */
  moviesSeriesDays: number;
  moviesComingSoonDays: number;
  /**
   * Below this many screenings a percentage is noise -- one screening is not
   * "100% Sala Platino" -- so the card shows raw counts instead.
   */
  moviesMinScreeningsForPct: number;
  /** Cinépolis rotates the billboard on Thursdays (Python Monday=0). */
  billboardRotationWeekday: number;
  /**
   * Tentpoles open Wednesday for previews: Spider-Man opened 2026-07-29, the
   * day before its rotation. Without a day of lead it reads as a holdover on
   * its own opening week.
   */
  billboardPreviewLeadDays: number;
}

const DEFAULTS: DashboardConfig = {
  baselineWindowDays: 28,
  baselineBandPct: 5.0,
  baselineScrapeCutoffUtc: '19:00',
  moviesCardLimit: 12,
  moviesSeriesDays: 13,
  moviesComingSoonDays: 21,
  moviesMinScreeningsForPct: 10,
  billboardRotationWeekday: 3,
  billboardPreviewLeadDays: 1,
};

/** Read a numeric override, failing loudly rather than silently defaulting. */
function num(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw === '') return fallback;
  const value = Number(raw);
  if (!Number.isFinite(value)) {
    throw new Error(`${name}=${JSON.stringify(raw)} is not a number`);
  }
  return value;
}

export function configFromEnv(): DashboardConfig {
  return {
    baselineWindowDays: num('CINEPOLIS_BASELINE_WINDOW_DAYS', DEFAULTS.baselineWindowDays),
    baselineBandPct: num('CINEPOLIS_BASELINE_BAND_PCT', DEFAULTS.baselineBandPct),
    baselineScrapeCutoffUtc:
      process.env.CINEPOLIS_BASELINE_SCRAPE_CUTOFF_UTC ?? DEFAULTS.baselineScrapeCutoffUtc,
    moviesCardLimit: num('CINEPOLIS_MOVIES_CARD_LIMIT', DEFAULTS.moviesCardLimit),
    moviesSeriesDays: num('CINEPOLIS_MOVIES_SERIES_DAYS', DEFAULTS.moviesSeriesDays),
    moviesComingSoonDays: num('CINEPOLIS_MOVIES_COMING_SOON_DAYS', DEFAULTS.moviesComingSoonDays),
    moviesMinScreeningsForPct: num(
      'CINEPOLIS_MOVIES_MIN_SCREENINGS_FOR_PCT',
      DEFAULTS.moviesMinScreeningsForPct,
    ),
    billboardRotationWeekday: num(
      'CINEPOLIS_ROTATION_WEEKDAY',
      DEFAULTS.billboardRotationWeekday,
    ),
    billboardPreviewLeadDays: num(
      'CINEPOLIS_PREVIEW_LEAD_DAYS',
      DEFAULTS.billboardPreviewLeadDays,
    ),
  };
}
