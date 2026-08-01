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
    from datetime import datetime

    return Path, datetime, duckdb, mo


@app.cell
def _(datetime):
    today = datetime.today().strftime('%Y-%m-%d')
    return (today,)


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
def _(conn1, today):
    conn1.execute(f"""
    WITH show_counts as (
        SELECT 
            show_date,
            movie_id,
            mv.title,
            COUNT(DISTINCT theater_id) as cines, 
            COUNT(movie_id) as shows
        FROM showtimes as sh
        LEFT JOIN movies as mv ON mv.id = sh.movie_id
        WHERE show_date = '{today}'
        GROUP BY 1,2,3
    )
    SELECT 
        show_date,
        movie_id,
        title,
        cines,
        shows,
        ROUND(shows * 100.0 / (SELECT SUM(shows) FROM show_counts), 2) as shows_pct
    FROM show_counts
    ORDER BY shows DESC
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    WITH show_lang as (SELECT format, language, COUNT(*) as show_count
    FROM showtimes 
    WHERE movie_id = 6
    GROUP BY 1,2
    ORDER BY show_count DESC)

    SELECT *, ROUND(show_count * 100 / (SELECT SUM(show_count) FROM show_lang),2) as pct_r
    FROM show_lang

    """).df()
    return


@app.cell(hide_code=True)
def _(conn1, mo):
    movie_theaters = conn1.execute("""
    FROM theaters
    """).df()

    city_theater = movie_theaters['city'].drop_duplicates().to_list()

    # With search functionality
    dropdown_city = mo.ui.dropdown(
        options=city_theater,
        value="Acámbaro",
        label="Choose a city",
        searchable=True,
    )
    dropdown_city
    # movie_theaters['external_id'].to_list()
    return city_theater, dropdown_city, movie_theaters


@app.cell
def _(conn1, dropdown_city, today):
    theater_ids = conn1.execute(f"""
    SELECT DISTINCT id
    FROM theaters
    WHERE city = '{dropdown_city.value}'
    """).df()['id'].tolist()


    conn1.execute(f"""
    SELECT movie_id,mv.title, COUNT(DISTINCT theater_id) cines, COUNT(movie_id) shows
    FROM showtimes as sh
    LEFT JOIN movies as mv ON mv.id = sh.movie_id
    WHERE theater_id IN ({','.join(map(str, theater_ids))})
    AND show_date = '{today}'
    GROUP BY 1,2
    ORDER BY shows DESC
    """).df()
    return (theater_ids,)


@app.cell
def _(conn1, theater_ids, today):
    conn1.execute(f"""
    SELECT movie_id,mv.title,COUNT(DISTINCT theater_id) cines, COUNT(movie_id) shows
    FROM showtimes as sh
    LEFT JOIN movies as mv ON mv.id = sh.movie_id
    WHERE theater_id IN ({','.join(map(str, theater_ids))})
    AND show_date = '{today}'
    GROUP BY 1,2
    """).df()
    return


@app.cell
def _(conn1, theater_ids):
    conn1.execute(f"""FROM showtimes 
    WHERE theater_id IN ({','.join(map(str, theater_ids))})""").df()
    return


@app.cell
def _(conn1):
    conn1.execute("""FROM movies""").df()
    return


@app.cell
def _():
    return


@app.cell
def _(city_theater, mo):
    # With search functionality
    dropdown_theaters1 = mo.ui.dropdown(
        options=city_theater,
        value="Acámbaro",
        label="Choose a Theater",
        searchable=True,
    )
    return


@app.cell
def _(dropdown_city, movie_theaters):
    movie_theaters[movie_theaters['city'] == dropdown_city.value]
    return


@app.cell
def _(conn1):
    conn1.execute("""
    FROM scrape_runs 
    ORDER BY finished_at DESC
    LIMIT 5
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT mv.external_id,st.taken_at, st.movie_id, st.theater_id, st.show_datetime, st.sold, st.total_seats, st.minutes_before,
    FROM  seat_timeseries as st
    LEFT JOIN movies as mv ON st.movie_id = mv.id
    WHERE CAST(show_datetime as date) = '2026-07-31' and external_id = 'spider-man-un-nuevo-dia'
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT DISTINCT st.show_datetime
    FROM  seat_timeseries as st
    LEFT JOIN movies as mv ON st.movie_id = mv.id
    WHERE CAST(show_datetime as date) = '2026-07-31' and external_id = 'spider-man-un-nuevo-dia'
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT mv.external_id,st.taken_at, st.show_datetime, st.sold, st.total_seats, st.minutes_before,
    FROM  seat_timeseries as st
    LEFT JOIN movies as mv ON st.movie_id = mv.id
    WHERE show_datetime = '2026-07-31T11:30:00' and external_id = 'spider-man-un-nuevo-dia'
    ORDER BY taken_at ASC
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""FROM seat_timeseries limit 2""").df()
    return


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
    WHERE show_datetime >= '2026-07-26' and external_id = 'la-odisea'
    """).df()
    return


@app.cell
def _(conn1):
    conn1.execute("""
    SELECT movie_id, show_datetime, taken_at, sold, total_seats, ROUND((sold/total_seats) * 100,2) as cc
    FROM seat_timeseries
    WHERE movie_id = 1 and show_datetime = '2026-07-26T12:35:00'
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
def _(conn1):
    conn1.execute("""SELECT DISTINCT CAST(show_datetime as date) FROM seat_manual_snapshots""").df()
    return


@app.cell
def _():
    return


if __name__ == "__main__":
    app.run()
