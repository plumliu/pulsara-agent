from base64 import b64decode
from importlib.resources import files

import html5lib

from pulsara_agent.conversation_kernel.mcp.oauth_callback_page import (
    oauth_callback_response,
)


def test_callback_page_is_self_contained_and_escapes_text():
    title, description = "<title>", '<script>"test"</script>'
    response = oauth_callback_response(title, description, status=400)
    assert response.status == 400
    assert response.content_type == "text/html"
    assert response.charset == "utf-8"
    page = html5lib.parse(response.text, namespaceHTMLElements=False)
    assert page.get("lang") == "zh-CN"
    viewport = page.find(".//meta[@name='viewport']")
    assert "width=device-width" in {field.strip() for field in viewport.get("content").split(",")}
    assert page.findall(".//script") == []
    assert page.findall(".//link") == []
    main = page.find(".//main")
    assert main.findtext(".//h1") == title
    assert main.findtext(".//p") == description
    assert main.attrib["aria-labelledby"] == main.find(".//h1").attrib["id"]
    link, = page.findall(".//a")
    assert link.attrib["href"] == "pulsara://oauth/return"
    assert "".join(link.itertext()).strip()
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"


def test_callback_page_uses_desktop_logo_and_only_result_copy():
    title = "授权成功"
    response = oauth_callback_response(title, "", outcome="success")
    page = html5lib.parse(response.text, namespaceHTMLElements=False)
    assert page.findtext(".//h1") == title
    assert not any("".join(p.itertext()).strip() for p in page.findall(".//p"))
    logo, = page.findall(".//img")
    media, payload = logo.attrib["src"].split(",", 1)
    assert media == "data:image/png;base64"
    assert b64decode(payload, validate=True) == files("pulsara_agent.desktop_app").joinpath(
        "static/assets/pulsara-icon.png"
    ).read_bytes()
