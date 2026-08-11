"""Dataclasses representing scraped entities."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass
class Theater:
    external_id: str
    name: str
    city: str | None = None
    state: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    url: str | None = None


@dataclass
class Movie:
    external_id: str
    title: str
    duration_min: int | None = None
    rating: str | None = None
    genre: str | None = None
    synopsis: str | None = None
    poster_url: str | None = None
    original_name: str | None = None
    distributor: str | None = None
    # Actual theatrical release date (YYYY-MM-DD), from the API. Not to be
    # confused with when we first saw the title -- see movies.release_date.
    release_date: str | None = None
    # Only Cinemex publishes these, and it does so in the same billboard
    # response, so they cost nothing extra. Always None for Cinepolis.
    director: str | None = None
    cast_list: str | None = None
    country: str | None = None
    year: str | None = None


@dataclass
class Showing:
    theater_external_id: str
    movie_external_id: str
    show_date: str          # YYYY-MM-DD
    formats: str | None = None      # CSV, e.g. "2D,IMAX"
    languages: str | None = None    # CSV, e.g. "es,en"


@dataclass
class Showtime:
    theater_external_id: str
    movie_external_id: str
    show_datetime: str      # "YYYY-MM-DDTHH:MM:SS" in cinema local timezone
    show_date: str          # YYYY-MM-DD, derived from show_datetime
    show_time: str          # HH:MM, derived from show_datetime
    format: str | None = None       # e.g. "2D", "3D", "IMAX"
    language: str | None = None     # e.g. "ESP", "SUB"
    screen: str | None = None       # auditorium number
    session_id: str | None = None   # Vista booking session id
    experience: str | None = None   # e.g. "VIP", "MacroXE"
    movie_vista_id: str | None = None
    cinema_vista_id: str | None = None


@dataclass
class ScrapeRun:
    id: int
    started_at: str
    status: str
    finished_at: str | None = None
    theaters_total: int | None = None
    theaters_scraped: int | None = None
    theaters_failed: int | None = None
    showings_written: int | None = None
    error: str | None = None
