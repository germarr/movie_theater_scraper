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
    WITH aah as (SELECT theater_id,STRFTIME('%H:00:00', CAST(show_datetime AS TIMESTAMP)) AS show_time,COUNT(*) as shows
    FROM showtimes
    WHERE show_date = '2026-07-24'
    GROUP BY theater_id, show_time,show_datetime)

    SELECT theater_id, COUNT(sh)
    FROM aah

    """).df()
    return


@app.cell
def _():
    return


if __name__ == "__main__":
    app.run()
