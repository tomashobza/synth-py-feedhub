import pytest

from feedhub.sanitize import excerpt, html_to_text, plain_title, sanitize_html

BASE = "https://example.com/blog/post"


class TestSanitizeHTML:
    def test_empty(self) -> None:
        assert sanitize_html(None) is None
        assert sanitize_html("") is None
        assert sanitize_html("<script>x</script>") is None

    @pytest.mark.parametrize(
        "dirty",
        [
            "<script>alert(1)</script>",
            "<style>body{display:none}</style>",
            '<iframe src="https://evil.example"></iframe>',
            '<object data="x.swf"></object>',
            '<form action="/steal"><input name="pw"></form>',
            "<!-- tracking comment -->",
        ],
    )
    def test_dangerous_elements_are_removed(self, dirty: str) -> None:
        cleaned = sanitize_html(f"<p>ok</p>{dirty}") or ""
        assert cleaned == "<p>ok</p>"

    def test_event_handlers_and_styles_are_stripped(self) -> None:
        cleaned = sanitize_html('<p onclick="x()" style="color:red" class="c">hi</p>')
        assert cleaned == "<p>hi</p>"

    @pytest.mark.parametrize(
        "href",
        ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<b>x</b>", "vbscript:x"],
    )
    def test_unsafe_url_schemes_are_removed(self, href: str) -> None:
        cleaned = sanitize_html(f'<a href="{href}">x</a>') or ""
        assert "href" not in cleaned
        assert ">x</a>" in cleaned

    def test_relative_urls_become_absolute(self) -> None:
        cleaned = sanitize_html('<a href="../about">a</a><img src="img/p.png" alt="p">', BASE)
        assert 'href="https://example.com/about"' in (cleaned or "")
        assert 'src="https://example.com/blog/img/p.png"' in (cleaned or "")

    def test_links_get_safe_rel(self) -> None:
        cleaned = sanitize_html('<a href="https://x.example" rel="opener">x</a>') or ""
        assert 'rel="noopener noreferrer nofollow"' in cleaned

    def test_srcset_is_rewritten_and_filtered(self) -> None:
        cleaned = sanitize_html(
            '<img src="a.png" srcset="a.png 1x, javascript:alert(1) 2x, /b.png 3x">', BASE
        )
        assert 'srcset="https://example.com/blog/a.png 1x, https://example.com/b.png 3x"' in (
            cleaned or ""
        )

    def test_tracking_pixels_are_dropped(self) -> None:
        cleaned = sanitize_html(
            '<p>text</p><img src="https://t.example/p.gif" width="1" height="1">'
            "<img src='https://t.example/q.gif' height='0' width='0' />"
        )
        assert cleaned == "<p>text</p>"

    def test_regular_images_keep_dimensions(self) -> None:
        cleaned = sanitize_html('<img src="https://x.example/a.png" width="640" height="480">')
        assert cleaned is not None
        assert 'width="640"' in cleaned
        assert 'height="480"' in cleaned

    def test_mailto_is_allowed(self) -> None:
        assert 'href="mailto:a@example.com"' in (
            sanitize_html('<a href="mailto:a@example.com">m</a>') or ""
        )

    def test_tables_and_code_survive(self) -> None:
        html = '<table><tr><td colspan="2">x</td></tr></table><pre><code>a &lt; b</code></pre>'
        cleaned = sanitize_html(html) or ""
        assert '<td colspan="2">x</td>' in cleaned
        assert "<pre><code>a &lt; b</code></pre>" in cleaned


class TestText:
    def test_block_elements_become_lines(self) -> None:
        assert html_to_text("<h1>T</h1><p>One <b>two</b></p><ul><li>a</li><li>b</li></ul>") == (
            "T\nOne two\na\nb"
        )

    def test_entities_and_nbsp(self) -> None:
        assert html_to_text("<p>Caf&eacute;&nbsp;&amp;&#160;bar</p>") == "Café & bar"

    def test_script_content_is_ignored(self) -> None:
        assert html_to_text("<p>a</p><script>var x = 1;</script><style>p{}</style>b") == "a\nb"

    def test_plain_text_passthrough(self) -> None:
        assert html_to_text("  just   text ") == "just text"
        assert html_to_text(None) == ""

    def test_excerpt_cuts_on_word_boundary(self) -> None:
        assert excerpt("<p>alpha beta gamma delta</p>", limit=14) == "alpha beta…"
        assert excerpt("<p>short</p>") == "short"
        assert excerpt("") is None
        assert excerpt("<p>a, b, c, d</p>", limit=5) == "a, b…"

    def test_plain_title(self) -> None:
        assert plain_title("  <b>Hello</b>\n world ") == "Hello world"
        assert plain_title("Tom &amp; Jerry") == "Tom & Jerry"
        assert plain_title("   ") is None
        assert plain_title(None) is None
