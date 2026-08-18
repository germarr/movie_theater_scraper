/**
 * Form target for the date picker. GET /pick?chain=&date= 302s to the
 * right destination: today's date goes to the chain landing (richer
 * static page); any other date goes to the historical SSR URL.
 *
 * Explicitly SSR (not prerendered) because we need runtime today-vs-
 * picked comparison.
 */
export const prerender = false;

import type { APIRoute } from 'astro';
import { pickTarget } from '../lib/urls.ts';
import { isValidDate } from '../lib/urls.ts';
import type { Chain } from '../lib/types.ts';

export const GET: APIRoute = ({ url, redirect }) => {
  const chainRaw = url.searchParams.get('chain') ?? 'cinepolis';
  const date = url.searchParams.get('date');
  if (chainRaw !== 'cinepolis' && chainRaw !== 'cinemex') {
    return new Response('bad chain', { status: 400 });
  }
  if (!isValidDate(date)) {
    return new Response('bad date; expected YYYY-MM-DD', { status: 400 });
  }
  const chain: Chain = chainRaw;
  const todayIso = new Date().toISOString().slice(0, 10);
  return redirect(pickTarget(chain, date!, todayIso), 302);
};
