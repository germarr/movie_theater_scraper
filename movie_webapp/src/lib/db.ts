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

export function sql(): Sql {
  if (_sql) return _sql;

  const dsn = process.env.CINEPOLIS_PG_DSN ?? process.env.DATABASE_URL;
  if (dsn) {
    _sql = postgres(dsn, { max: 4, idle_timeout: 30 });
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
  });
  return _sql;
}
