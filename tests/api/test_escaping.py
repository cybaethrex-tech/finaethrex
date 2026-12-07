"""Untrusted text (analyst, evidence, notes) renders as inert text, never as markup.

The fixture's BOLT carries a <script> in its thesis, an attribute breakout in its
invalidation, tags in a key risk, and quotes and angle brackets in an evidence source.
"""

from html.parser import HTMLParser

from tests.api.helpers import post, proposal_id

# Every tag the templates themselves use. Anything else came from data.
TEMPLATE_TAGS = {
    "html", "head", "meta", "title", "link", "script", "body", "div", "strong", "span",
    "header", "nav", "a", "form", "input", "button", "main", "p", "h1", "h2", "h3", "h4",
    "section", "ul", "ol", "li", "details", "summary", "code", "dl", "dt", "dd", "label",
    "textarea", "article", "pre", "br", "table", "thead", "tbody", "tr", "th", "td",
    "select", "option", "aside", "footer", "blockquote", "small", "caption",
    "figure", "figcaption", "polyline", "line", "text",
    "svg", "path", "rect", "circle", "ellipse",
    # the sign-in page's scene and world-markets strip
    "g", "defs", "lineargradient", "radialgradient", "stop", "clippath", "filter",
    "fegaussianblur", "time",
}  # fmt: skip


class Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.attrs = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs.extend(attrs)
        if tag == "script":
            self.scripts.append(dict(attrs))


def parse(text):
    c = Collector()
    c.feed(text)
    return c


def assert_inert(text):
    c = parse(text)
    assert set(c.tags) <= TEMPLATE_TAGS, set(c.tags) - TEMPLATE_TAGS
    assert not [name for name, _ in c.attrs if name.startswith("on")]
    # Not deferred: it sets the remembered theme before the first paint.
    assert c.scripts == [{"src": "/static/app.js"}]
    assert "<script>" not in text and "<img" not in text and "<b>" not in text


def test_a_thesis_with_a_script_renders_inert(client, store):
    pid = proposal_id(store, "BOLT")
    for page in [f"/proposals/{pid}", "/proposals?tab=blocked", f"/proposals/{pid}/trace"]:
        text = client.get(page).text
        assert_inert(text)
        assert "Momentum is strong. &lt;script&gt;alert(&#34;thesis&#34;)&lt;/script&gt;" in text


def test_an_evidence_source_with_quotes_renders_inert(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'BOLT')}").text
    assert_inert(text)
    assert "Wire &#34;Breaking&#34; &lt;News&gt; &amp; Co&#39;s desk" in text
    assert "Shares jumped. &lt;img src=x onerror=alert(1)&gt;" in text
    assert "Close below 7.00 &#34; onmouseover=&#34;alert(1)" in text
    assert "&lt;b&gt;Regulatory&lt;/b&gt; review" in text


def test_the_trace_page_keeps_the_logged_prompt_and_responses_inert(client, store):
    text = client.get(f"/proposals/{proposal_id(store, 'BOLT')}/trace").text
    assert_inert(text)
    assert "Prompt sent" in text


def test_a_hostile_note_and_reason_render_inert(client, store):
    pid = proposal_id(store, "BOLT")
    post(client, f"/proposals/{pid}/reject", {"note": '<script>x()</script>" onclick="y'})
    reason = "<img src=x onerror=alert(1)> \"'"
    exit_ = post(client, "/attention/exit", {"symbol": "HLDB", "reason": reason}, follow=False)
    exit_page = exit_.headers["location"].split("?")[0]
    for page in [
        f"/proposals/{pid}",
        exit_page,
        f"{exit_page}/trace",
        "/research?q=BOLT",
        "/symbols/BOLT",
    ]:
        text = client.get(page).text
        assert_inert(text)
    assert (
        "&lt;script&gt;x()&lt;/script&gt;&#34; onclick=&#34;y"
        in client.get(f"/proposals/{pid}").text
    )


def test_every_page_is_inert(client, store):
    from tests.api.test_pages import all_pages

    for page in all_pages(store):
        assert_inert(client.get(page).text)


class Nesting(HTMLParser):
    """Finds a <details> (the help element) inside a <p>: browsers close the <p> there,
    which breaks the line in the middle of a sentence."""

    def __init__(self):
        super().__init__()
        self.open_p = 0
        self.bad = 0

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.open_p += 1
        elif tag in ("details", "div", "ul", "ol", "table", "figure") and self.open_p:
            self.bad += 1

    def handle_endtag(self, tag):
        if tag == "p" and self.open_p:
            self.open_p -= 1


def test_no_block_element_sits_inside_a_paragraph(client, store):
    from tests.api.test_pages import all_pages

    for page in all_pages(store):
        response = client.get(page)
        if response.status_code != 200:
            continue
        n = Nesting()
        n.feed(response.text)
        assert n.bad == 0, page
