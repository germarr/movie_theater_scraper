/**
 * TypeScript mirror of the Python snapshot JSON shape.
 *
 * The Python builder is authoritative — this file just codifies what
 * lands on disk so the Astro pages can consume it type-safely. All
 * optional keys (`?`) correspond to panels the chain config may omit;
 * see theater_scraper/dashboard/chain_config.py.
 *
 * When the builder bumps SNAPSHOT_VERSION, update the literal below
 * and add or remove optional keys as needed.
 */

export type Chain = 'cinepolis' | 'cinemex';

export const SNAPSHOT_VERSION = 3 as const;

export interface Baseline {
  samples: number;
  median: number | null;
  delta_pct: number | null;
  verdict:
    | 'typical'
    | 'above'
    | 'below'
    | 'insufficient'
    | 'unknown'
    | null;
  confidence: 'low' | 'medium' | 'high';
  excluded_days: string[];
  same_weekday?: Baseline;
  note?: string;
}

export interface HeadlineBlock {
  value: number;
  baseline: Baseline;
}

export interface HistoryPoint {
  show_date: string;
  dow: number;
  screenings: number;
  movies: number;
  theaters: number;
  auditoriums: number;
  complete: boolean;
}

export interface BreakdownItem {
  key: string;
  label: string;
  count: number;
  pct: number;
  pct_of_screenings?: number;  // genre panel only
  theaters?: number;           // complex_type panel only
}

export interface BreakdownPanel {
  total: number;
  basis: 'screenings' | 'genre_tags';
  note?: string;
  items: BreakdownItem[];
}

export interface Film {
  movie_id: number;
  title: string;
  rating: string | null;
  duration_min: number | null;
  genres: string[];
  poster_url: string | null;
  distributor: string | null;
  release_date: string | null;
  status: 'new' | 'holdover';
  start_unknown: boolean;
  screenings: number;
  pct: number;
  theaters: number;
  auditoriums: number;
  screens_per_theater: number | null;
  premium: number;
  premium_pct: number | null;
  show_pct: boolean;
  week_over_week: {
    prev_screenings: number;
    prev_theaters: number;
    delta_pct: number | null;
  } | null;
  formats: {
    total: number;
    basis: 'screenings';
    items: BreakdownItem[];
    only_2d: boolean;
    extra: BreakdownItem[];
  };
  languages: {
    total: number;
    basis: 'screenings';
    items: BreakdownItem[];
    single: boolean;
  };
  series: number[];
}

export interface DepartedRow {
  movie_id: number;
  title: string;
  poster_url: string | null;
  prev_screenings: number;
  prev_theaters: number;
  last_show_date: string;
}

export interface FormatOwner {
  key: string;
  label: string;
  count: number;
  films: Array<{ title: string; count: number }>;
}

export interface ComingSoonRow {
  movie_id: number;
  title: string;
  poster_url: string | null;
  distributor: string | null;
  rating: string | null;
  debut_date: string;
  debut_screenings: number;
  debut_theaters: number;
  presale_only: boolean;
}

export interface MoviesSection {
  basis: 'screenings';
  total_screenings: number;
  film_count: number;
  card_limit: number;
  series_dates: string[];
  concentration: {
    top1_pct: number;
    top3_pct: number;
    top5_pct: number;
    tail_films: number;
    tail_pct: number;
  };
  films: Film[];
  // Optional groups -- absent for chains without rotation vocabulary.
  rotation?: {
    date: string;
    label: string;
    preview_lead_days: number;
    new_count: number;
    start_unknown_count: number;
    data_floor: string | null;
  };
  week_over_week?: {
    compare_date: string | null;
    available: boolean;
  };
  format_owners?: FormatOwner[];
  coming_soon?: {
    horizon_days: number;
    reliable_through: string | null;
    rows: ComingSoonRow[];
  };
  departed?: DepartedRow[];
}

export interface StateRow {
  state: string;
  theaters: number;
  screenings: number;
  pct: number;
}

export interface TheaterRow {
  name: string;
  city: string;
  state: string;
  is_vip: boolean;
  auditoriums: number;
  screenings: number;
  movies: number;
}

export interface Snapshot {
  version: 3;
  chain: Chain;
  generated_at: string;
  show_date: string;
  show_date_label: string;
  source: {
    latest_run_id: number | null;
    showtimes_last_scraped_at: string | null;
  };
  headline: {
    movies: HeadlineBlock;
    screenings: HeadlineBlock;
    theaters: HeadlineBlock;
    auditoriums: HeadlineBlock;
  };
  history: HistoryPoint[];
  // Absent panels are simply not keys on the object; guard with `?.`
  // or `snap.breakdowns.screen_type &&` in templates.
  breakdowns: {
    screen_type?: BreakdownPanel;
    language?: BreakdownPanel;
    genre?: BreakdownPanel;
    complex_type?: BreakdownPanel;
  };
  tables: {
    states: {
      truncated_to: number;
      total_states: number;
      unmapped_screenings: number;
      rows: StateRow[];
    };
    theaters: {
      truncated_to: number;
      sort: 'auditoriums';
      rows: TheaterRow[];
    };
  };
  movies?: MoviesSection;
}
