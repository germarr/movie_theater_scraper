/**
 * Formatters matched to the Python side so the two dashboards render
 * numbers and dates identically.
 *
 * - `thousands`: matches the Jinja filter `f"{n:,}".replace(",", " ")`.
 * - `dateLabelEs`: matches theater_scraper.dashboard.build.date_label_es.
 */

const MONTHS_ES = [
  'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
  'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
];
// Local weekday index: 0 = Sunday .. 6 = Saturday.
const DAYS_ES = [
  'domingo', 'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado',
];

export function thousands(n: number): string {
  return n.toLocaleString('en-US').replace(/,/g, ' ');
}

export function dateLabelEs(iso: string): string {
  // Parse as local midnight -- iso is a bare date and Date's UTC parser
  // would drift into the previous day in a UTC-6 timezone.
  const [y, m, d] = iso.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  return `${DAYS_ES[dt.getDay()]} ${dt.getDate()} de ${MONTHS_ES[dt.getMonth()]} de ${dt.getFullYear()}`;
}
