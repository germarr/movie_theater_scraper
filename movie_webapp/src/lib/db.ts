/**
 * Lazy Postgres pool for the SSR historical pages.
 *
 * Reads the same env vars as scripts/sync_postgres.py:
 *   CINEPOLIS_PG_DSN | DATABASE_URL (single URL wins)
 *   PGHOST / PGPORT / PGUSER / PGPASSWORD / PGDATABASE / PGSSLMODE
 *
 * Kept lazy so `astro build` doesn't require credentials.
 * `max: 4` is generous for a dashboard that will realistically see one
 * concurrent visitor; keeps the mirror's connection budget untouched.
 */
import postgres from 'postgres';

type Sql = ReturnType<typeof postgres>;
let _sql: Sql | null = null;

/**
 * Statement counter, enabled with CINEPOLIS_PG_DEBUG=1.
 *
 * Exists to guard one invariant: a publish costs a flat number of statements
 * no matter how many days the archive holds. Prerendering the whole archive
 * is only affordable while that holds, and the way it silently stops holding
 * is someone moving a query out of `getStaticPaths` and into a page body,
 * where it runs once per page. Count it, don't assume it.
 */
let _queries = 0;
export function queryCount(): number {
  return _queries;
}

function debugOptions() {
  if (process.env.CINEPOLIS_PG_DEBUG !== '1') return {};
  return {
    debug: (_conn: number, query: string) => {
      _queries += 1;
      const flat = query.replace(/\s+/g, ' ').trim().slice(0, 110);
      console.error(`[pg ${String(_queries).padStart(3)}] ${flat}`);
    },
  };
}

export function sql(): Sql {
  if (_sql) return _sql;

  const dsn = process.env.CINEPOLIS_PG_DSN ?? process.env.DATABASE_URL;
  if (dsn) {
    _sql = postgres(dsn, { max: 4, idle_timeout: 30, ...debugOptions() });
    return _sql;
  }

  const { PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE, PGSSLMODE } = process.env;
  if (!PGHOST || !PGUSER || !PGPASSWORD || !PGDATABASE) {
    throw new Error(
      'Postgres credentials missing; set PGHOST/PGUSER/PGPASSWORD/PGDATABASE ' +
        'or CINEPOLIS_PG_DSN. See .env.example.',
    );
  }
  _sql = postgres({
    host: PGHOST,
    port: Number(PGPORT ?? 5432),
    user: PGUSER,
    password: PGPASSWORD,
    database: PGDATABASE,
    ssl: (PGSSLMODE ?? 'require') === 'disable' ? false : 'require',
    max: 4,
    idle_timeout: 30,
    ...debugOptions(),
  });
  return _sql;
}
