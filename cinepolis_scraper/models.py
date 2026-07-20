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


@dataclass
class Showing:
    theater_external_id: str
    movie_external_id: str
    show_date: str  # YYYY-MM-DD
    show_time: str  # HH:MM
    format: str | None = None
    language: str | None = None
    room: str | None = None
    booking_url: str | None = None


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
