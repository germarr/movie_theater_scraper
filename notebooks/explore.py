import marimo

__generated_with = "0.23.14"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo
    import duckdb
    import pandas as pd
    # import altair as alt
    import os
    from urllib.parse import quote
    from pathlib import Path

    return Path, duckdb


@app.cell
def _(Path, duckdb, live):
    db_path = Path('/Users/gerardomartinez/Documents/cinepolis_scrapper/data/cinepolis_v2.db')
    db_path1 = Path('/Users/gerardomartinez/Documents/cinepolis_scrapper/data/cinepolis.db')


    if not db_path.exists():
        raise FileNotFoundError(
            f"Could not locate database at {db_path}"
            + ("  (live=True but no live.db yet — start `python -m live.poll`)" if live else "")
        )

    conn = duckdb.connect(str(db_path), read_only=True)
    conn1 = duckdb.connect(str(db_path1), read_only=True)
    return conn, conn1


@app.cell
def _(conn1):
    conn1.execute("""
    from theaters
    where city = 
    """).df()
    return


@app.cell
def _(conn):
    conn.execute("""
    from movies
    limit 5
    """).df()
    return


@app.cell
def _(conn):
    conn.execute("""
    WITH gg as (
    SELECT movie_id,m.external_id, m.title, COUNT(m.external_id) as movie_count
    FROM showtimes
    LEFT JOIN movies as m ON showtimes.movie_id = m.id
    WHERE show_date = '2026-07-24' and theater_id = 189
    GROUP BY movie_id,m.external_id, m.title
    ORDER BY movie_count DESC
    )

    SELECT *, SUM(movie_count) OVER(ORDER BY movie_count DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as agg
    FROM gg
    ORDER BY movie_count DESC

    """).df()
    return


@app.cell
def _(conn):
    conn.execute("""
    WITH aah as (SELECT theater_id,STRFTIME('%H:00:00', CAST(show_datetime AS TIMESTAMP)) AS show_time,COUNT(*) as shows
    FROM showtimes
    WHERE show_date = '2026-07-24'
    GROUP BY theater_id, show_time,show_datetime)

    SELECT theater_id, COUNT(show_time) as shows, t.name, t.external_id
    FROM aah
    LEFT JOIN theaters as t ON t.id = aah.theater_id
    GROUP BY theater_id, t.name, t.external_id
    ORDER BY shows DESC
    """).df()
    return


@app.cell
def _():
    return


if __name__ == "__main__":
    app.run()
