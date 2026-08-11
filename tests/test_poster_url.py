"""Building a usable poster URL out of the API's `media` list.

The API hands back a directory-ish path plus a separate filename, and the path
carries a Pimcore instance prefix the CDN refuses to serve. Each step below was
checked against the live CDN before being encoded here.
"""
import json

from theater_scraper.chains.cinepolis.parse import _release_date, parse_movies_data, poster_url_from_media

# The real shape, from tests/fixtures/movies_catalog.json.
SPIDER_MEDIA = [
    {"type": "image", "code": "movie_card", "resource": "resource.jpg",
     "sizes": {"small": "/pimcore/19229/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/SMBND_900x900_3/",
               "medium": "/pimcore/19229/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/SMBND_900x900_3/",
               "large": "/pimcore/19229/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/SMBND_900x900_3/"}},
    {"type": "image", "code": "poster", "resource": "resource.jpg",
     "sizes": {"small": "/pimcore/19229/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/80x80_53/",
               "medium": "/pimcore/19229/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/SMBND_107x160_5/",
               "large": "/pimcore/19229/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/SMBND_720x1022_2/"}},
    {"type": "video", "code": "trailer_mp4", "resource": "resource.mp4",
     "sizes": {"small": "/pimcore/19229/assets/Mexico/Trailers/SMBND/", "medium": None, "large": None}},
]

HOST = "https://pimcore-content.cinepolis.com"


def test_builds_the_verified_url():
    # Medium, because it is ~15 KB against ~350 KB for large -- the difference
    # between a page of posters and 8 MB of them.
    assert poster_url_from_media(SPIDER_MEDIA) == (
        HOST + "/assets/Mexico/Tickets/Movies/SpiderManUnNuevoDia/Es/SMBND_107x160_5.jpg"
    )


def test_size_is_selectable():
    assert poster_url_from_media(SPIDER_MEDIA, size="large").endswith("SMBND_720x1022_2.jpg")
    assert poster_url_from_media(SPIDER_MEDIA, size="small").endswith("80x80_53.jpg")


def test_strips_the_pimcore_instance_prefix():
    # Leaving /pimcore/<id> on gets an S3 AccessDenied.
    assert "/pimcore/" not in poster_url_from_media(SPIDER_MEDIA)


def test_picks_the_poster_not_the_movie_card():
    assert "900x900" not in poster_url_from_media(SPIDER_MEDIA)


def test_extension_comes_from_the_resource_filename():
    media = [{"code": "poster", "resource": "resource.png",
              "sizes": {"medium": "/pimcore/1/assets/x/y_1/"}}]
    assert poster_url_from_media(media).endswith("y_1.png")


def test_no_poster_entry_returns_none():
    assert poster_url_from_media([{"code": "carousel", "resource": "r.jpg",
                                   "sizes": {"medium": "/pimcore/1/assets/a/"}}]) is None


def test_empty_or_missing_media_returns_none():
    assert poster_url_from_media([]) is None
    assert poster_url_from_media(None) is None


def test_poster_without_the_requested_size_returns_none():
    assert poster_url_from_media([{"code": "poster", "resource": "r.jpg",
                                   "sizes": {"medium": None}}]) is None


def test_release_date_drops_the_meaningless_time():
    assert _release_date("2026-07-29T06:00") == "2026-07-29"
    assert _release_date(None) is None
    assert _release_date("") is None


def test_parses_the_captured_fixture(fixtures_dir):
    payload = json.loads((fixtures_dir / "movies_catalog.json").read_text(encoding="utf-8"))
    movies, _ = parse_movies_data(payload, show_date="2026-08-07")
    assert movies, "fixture should carry at least one film"
    for m in movies:
        assert m.poster_url and m.poster_url.startswith(HOST)
        assert m.release_date and len(m.release_date) == 10
        assert m.title == m.title.strip()   # some titles arrive padded
