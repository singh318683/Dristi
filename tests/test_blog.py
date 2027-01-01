"""Crawlable blog, sitemap, and robots routes."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import app  # noqa: E402

ARTICLE = "/blog/2027-ekadashi-and-major-hindu-festivals-us-timezones"
CANONICAL = "https://drishti.ikshana-solutions.com" + ARTICLE


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DRISHTI_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


def test_blog_index_lists_the_2027_article(client):
    r = client.get("/blog")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    html = r.text
    assert "2027 Ekadashi &amp; Major Hindu Festival Dates for US Time Zones (EST &amp; PST)" in html
    assert 'datetime="2027-01-01"' in html
    assert "Verified 2027 Hindu festival and Ekadashi dates for US EST and PST vs. India IST." in html
    assert f'href="{ARTICLE}"' in html
    assert 'rel="canonical" href="https://drishti.ikshana-solutions.com/blog"' in html
    slash = client.get("/blog/")
    assert slash.status_code == 200
    assert ARTICLE in slash.text


def test_article_is_server_rendered_html_with_seo_tags(client):
    r = client.get(ARTICLE)
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    html = r.text
    assert "<title>2027 Ekadashi &amp; Major Hindu Festival Dates for US Time Zones (EST &amp; PST) | Drishti - AI Jyotish</title>" in html
    assert 'name="description" content="Verified 2027 Hindu festival and Ekadashi dates for US EST and PST vs. India IST. Learn why US dates shift a day earlier and check your city\'s Panchang.">' in html
    assert f'rel="canonical" href="{CANONICAL}"' in html
    assert 'property="og:title"' in html
    assert 'property="og:description"' in html
    assert f'property="og:url" content="{CANONICAL}"' in html
    assert 'property="og:type" content="article"' in html
    assert "If you live in the United States, Canada, or the UK" in html
    assert "Makar Sankranti / Pongal" in html
    assert "Saphala Ekadashi" in html
    assert "Diwali (Lakshmi Puja)" in html
    assert 'class="table-wrap"' in html
    assert "https://play.google.com/store/apps/details?id=com.ikshana.drishti" in html
    assert "https://apps.apple.com/app/id6836943292" in html
    assert "Ask Acharya" in html and "$0.99 per question" in html
    assert "private chat or voice call" in html
    assert "Astrology offers guidance, not guarantees." in html
    lowered = html.lower()
    assert "free question" not in lowered
    assert "ask acharya is free" not in lowered
    assert "video call" not in lowered
    payload = html.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0]
    data = json.loads(payload)
    assert data["@type"] == "Article"
    assert data["datePublished"] == "2027-01-01"
    assert data["publisher"]["name"] == "Ikshana Solutions"
    assert data["headline"].startswith("2027 Ekadashi")


def test_sitemap_and_robots(client):
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "text/plain" in robots.headers["content-type"]
    assert "Sitemap: https://drishti.ikshana-solutions.com/sitemap.xml" in robots.text
    assert "Disallow:" not in robots.text
    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    xml = sitemap.text
    assert "https://drishti.ikshana-solutions.com/</loc>" in xml
    assert "https://drishti.ikshana-solutions.com/blog</loc>" in xml
    assert CANONICAL + "</loc>" in xml


def test_existing_pages_still_serve(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "Drishti · AI Jyotish" in home.text
    join = client.get("/join")
    assert join.status_code == 200
    assert "Astrologer sign-up" in join.text
    admin = client.get("/admin", follow_redirects=False)
    assert admin.status_code == 307
    assert admin.headers["location"] == "/#admin"
    privacy = client.get("/privacy")
    assert privacy.status_code == 200
    cities = client.get("/api/cities", params={"q": "delhi"})
    assert cities.status_code == 200
    assert cities.json()
