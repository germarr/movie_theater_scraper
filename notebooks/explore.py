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
def _(Path, db_path, duckdb, live):
    # db_path = Path('/Users/gerardomartinez/Documents/cinepolis_scrapper/data/cinepolis_v2.db')
    db_path1 = Path('/home/gerardomartinez/movie_theater_scraper/data/cinepolis.db')


    if not db_path1.exists():
        raise FileNotFoundError(
            f"Could not locate database at {db_path}"
            + ("  (live=True but no live.db yet — start `python -m live.poll`)" if live else "")
        )

    # conn = duckdb.connect(str(db_path), read_only=True)
    conn1 = duckdb.connect(str(db_path1), read_only=True)
    return (conn1,)


@app.cell
def _(conn1):
    conn1.execute("""
    from theaters
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    from movies
    limit 5
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    WITH gg as (
    SELECT movie_id,m.external_id, m.title, COUNT(m.external_id) as movie_count
    FROM showtimes
    LEFT JOIN movies as m ON showtimes.movie_id = m.id
    WHERE show_date = '2026-07-25' and theater_id = 189
    GROUP BY movie_id,m.external_id, m.title
    ORDER BY movie_count DESC
    )

    SELECT *, SUM(movie_count) OVER(ORDER BY movie_count DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as agg
    FROM gg
    ORDER BY movie_count DESC

    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    WITH aah as (SELECT theater_id,STRFTIME('%H:00:00', CAST(show_datetime AS TIMESTAMP)) AS show_time,COUNT(*) as shows
    FROM showtimes
    WHERE show_date = '2026-07-25'
    GROUP BY theater_id, show_time,show_datetime)

    SELECT theater_id, COUNT(show_time) as shows, t.name, t.external_id
    FROM aah
    LEFT JOIN theaters as t ON t.id = aah.theater_id
    GROUP BY theater_id, t.name, t.external_id
    ORDER BY shows DESC
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    WITH df as (SELECT movie_id,theater_id,mv.external_id, SUM(sold) as sold, SUM(total_seats) as total_seats, 
    ROUND((SUM(sold) /SUM(total_seats)) *100,2) as occ
    FROM seat_manual_snapshots
    LEFT JOIN movies as mv ON mv.id = seat_manual_snapshots.movie_id
    GROUP BY 1,2,3
    ORDER BY total_seats DESC)

    SELECT *, SUM(total_seats) OVER(ORDER BY total_seats DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as agg
    FROM df

    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT movies.external_id,seat_timeseries.*
    FROM seat_timeseries
    LEFT JOIN movies ON movies.id = seat_timeseries.movie_id
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT movie_id, show_datetime, taken_at, sold, total_seats, ROUND((sold/total_seats) * 100,2) as cc
    FROM seat_timeseries
    WHERE movie_id = 3 and show_datetime = '2026-07-25T20:50:00'
    ORDER BY taken_at ASC
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT DISTINCT movie_id, show_datetime, movies.external_id
    FROM seat_timeseries
    LEFT JOIN movies ON movies.id = seat_timeseries.movie_id
    WHERE movie_id = 2
    ORDER BY show_datetime ASC
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT movie_id, show_datetime, taken_at, sold, total_seats, ROUND((sold/total_seats) * 100,2) as cc
    FROM seat_timeseries
    WHERE movie_id = 2 and show_datetime = '2026-07-25T20:40:00' and sold > 0
    ORDER BY taken_at ASC
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""FROM movies limit 5""").df()
    return


@app.cell
def _():
    return


if __name__ == "__main__":
    app.run()
