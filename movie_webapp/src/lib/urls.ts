/**
 * URL builders for the two chains and the two page kinds (SSG landing
 * vs SSR historical). Kept in one file so the routing decisions are
 * next to their tests.
 */
import type { Chain } from './types.ts';

export function landingFor(chain: Chain): string {
  return chain === 'cinepolis' ? '/' : '/cinemex';
}

export function dayPathFor(chain: Chain, date: string): string {
  return chain === 'cinepolis' ? `/day/${date}` : `/cinemex/day/${date}`;
}

export function isToday(date: string, todayIso: string): boolean {
  return date === todayIso;
}

export function isValidDate(s: string | null | undefined): boolean {
  return typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s);
}
