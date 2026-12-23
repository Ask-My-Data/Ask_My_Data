import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from askmydata.api.app import create_app

SOURCES = """
[sources.shop]
type = "sqlite"
path = "shop.sqlite"

[sources.files]
type = "csv"
path = "."

[sources.warehouse]
type = "postgres"
"""


class Page(HTMLParser):
    """The tags of a page, with their attributes, and the text of each tag."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: dict[str, str] = {}
        self._open: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        self._open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        while tag in self._open and self._open.pop() != tag:
            pass

    def handle_data(self, data: str) -> None:
        for tag in self._open:
            self.text[tag] = self.text.get(tag, "") + data

    def all(self, tag: str) -> list[dict[str, str | None]]:
        return [attrs for name, attrs in self.tags if name == tag]

    def radios(self) -> list[dict[str, str | None]]:
        return [attrs for attrs in self.all("input") if attrs.get("type") == "radio"]

    def words(self, tag: str) -> str:
        return " ".join(self.text.get(tag, "").split())


def client(tmp_path: Path, sources: str = SOURCES) -> TestClient:
    path = tmp_path / "sources.toml"
    path.write_text(sources)
    return TestClient(create_app(path), base_url="http://127.0.0.1")


@pytest.fixture
def web(tmp_path: Path) -> TestClient:
    return client(tmp_path)


def test_the_home_page_lists_every_source_with_its_kind(web: TestClient) -> None:
    page = Page(web.get("/").text)
    radios = page.radios()

    assert [radio["value"] for radio in radios] == ["shop", "files", "warehouse"]
    assert "SQLite file" in page.words("form")
    assert "CSV files" in page.words("form")
    assert "PostgreSQL" in page.words("form")
    assert page.all("form")[0]["action"] == "/ask"
    assert page.all("form")[0]["method"] == "get"


def test_every_radio_has_its_label_and_the_first_is_checked(web: TestClient) -> None:
    page = Page(web.get("/").text)
    radios = page.radios()
    labels = {attrs["for"] for attrs in page.all("label")}

    assert {radio["id"] for radio in radios} <= labels
    assert ["checked" in radio for radio in radios] == [True, False, False]
    assert page.words("legend") == "Data sources"
    assert page.all("button")[0]["type"] == "submit"


def test_the_change_source_link_keeps_the_chosen_source_checked(web: TestClient) -> None:
    page = Page(web.get("/", params={"source": "warehouse"}).text)
    radios = page.radios()

    assert ["checked" in radio for radio in radios] == [False, False, True]


def test_the_ask_page_shows_the_chosen_source(web: TestClient) -> None:
    page = Page(web.get("/ask", params={"source": "files"}).text)

    assert "Data source: files (CSV files)." in page.words("main")
    assert {"href": "/?source=files"} in page.all("a")


def test_an_unknown_source_gives_a_not_found_page(web: TestClient) -> None:
    response = web.get("/ask", params={"source": "missing"})

    assert response.status_code == 404
    assert Page(response.text).words("h1") == "Unknown data source"
    assert "missing" not in Page(response.text).words("main")


def test_the_ask_page_without_a_source_goes_back_to_the_choice(web: TestClient) -> None:
    response = web.get("/ask", follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (303, "/")


def test_an_invalid_configuration_shows_no_internal_detail(tmp_path: Path) -> None:
    response = client(tmp_path, '[sources.x]\ntype = "oracle"\n').get("/")

    assert response.status_code == 503
    assert "The data sources are not configured correctly." in response.text
    assert "oracle" not in response.text
    assert str(tmp_path) not in response.text


def test_a_source_name_is_escaped(tmp_path: Path) -> None:
    web = client(tmp_path, '[sources."<script>alert(1)</script>"]\ntype = "postgres"\n')

    for response in (
        web.get("/"),
        web.get("/ask", params={"source": "<script>alert(1)</script>"}),
    ):
        assert "<script>" not in response.text
        assert "&lt;script&gt;" in response.text
    assert "missing" not in web.get("/ask", params={"source": "<b>missing</b>"}).text


@pytest.mark.parametrize(
    "url", ["/", "/ask?source=files", "/ask?source=missing", "/?source=warehouse"]
)
def test_every_page_has_the_accessible_structure(web: TestClient, url: str) -> None:
    page = Page(web.get(url).text)
    tags = [name for name, _ in page.tags]
    skip_link = page.all("a")[0]

    assert page.all("html")[0]["lang"] == "en"
    assert page.words("title").endswith("· AskMyData")
    assert tags.count("h1") == 1
    assert tags.count("main") == 1
    assert {"header", "nav", "footer"} <= set(tags)
    assert all(attrs.get("aria-label") for attrs in page.all("nav"))
    assert skip_link["href"] == "#main"
    assert page.all("main")[0]["id"] == "main"


@pytest.mark.parametrize("url", ["/", "/ask?source=files", "/ask?source=missing"])
def test_pages_have_no_inline_script_or_style(web: TestClient, url: str) -> None:
    page = Page(web.get(url).text)

    assert not page.all("script")
    assert not page.all("style")
    assert not [attrs for _, attrs in page.tags if "style" in attrs]
    assert not [attrs for _, attrs in page.tags if any(key.startswith("on") for key in attrs)]


@pytest.mark.parametrize("url", ["/", "/ask?source=missing", "/static/app.css"])
def test_every_response_has_the_security_headers(web: TestClient, url: str) -> None:
    headers = web.get(url).headers
    policy = {
        item.split()[0]: item.split()[1:] for item in headers["content-security-policy"].split("; ")
    }

    assert policy == {
        "default-src": ["'self'"],
        "frame-ancestors": ["'none'"],
        "form-action": ["'self'"],
        "base-uri": ["'none'"],
    }
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_the_local_host_names_are_served(tmp_path: Path, host: str) -> None:
    assert client(tmp_path).get("/", headers={"host": host}).status_code == 200


def test_another_host_name_is_refused(web: TestClient) -> None:
    response = web.get("/", headers={"host": "attacker.example"})

    assert response.status_code == 400
    assert "files" not in response.text
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_stylesheet_is_served(web: TestClient) -> None:
    response = web.get("/static/app.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    assert re.search(r"^:focus-visible \{[^}]*outline: var\(--focus-width\)", response.text, re.M)


def test_there_is_no_api_description_yet(web: TestClient) -> None:
    assert web.get("/openapi.json").status_code == 404


def test_web_pages_stay_out_of_the_api_description(tmp_path: Path) -> None:
    paths = create_app(tmp_path / "sources.toml").openapi()["paths"]

    assert not {"/", "/ask"} & set(paths)


def test_an_empty_source_name_shows_the_configuration_page(tmp_path: Path) -> None:
    response = client(tmp_path, '[sources." "]\ntype = "postgres"\n').get("/")

    assert response.status_code == 503
    assert Page(response.text).words("h1") == "Data sources unavailable"
