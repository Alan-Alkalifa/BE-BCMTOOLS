"""The shared email frame: one look, the logo inside the message, nothing unescaped."""

from types import SimpleNamespace

from app.services.admin import mail, mail_layout


def test_every_email_has_the_logo_the_title_and_the_footer():
    html = mail.layout("Reset <b>it</b>", "<p>Hello</p>")
    assert "cid:bcm-logo" in html and 'alt="CIMB Niaga"' in html
    assert "<h1" in html and "Reset &lt;b&gt;it&lt;/b&gt;" in html  # the title is escaped
    assert "Internal use only" in html
    assert 'href="' not in html  # no button, no link without an action


def test_the_button_links_to_the_action_and_repeats_the_link_as_text():
    html = mail.layout("T", "<p>x</p>", "https://bcm.example/a?b=1&c=2", "Open it")
    # The button, then the same link as a link and as text, for clients that hide buttons.
    assert html.count("https://bcm.example/a?b=1&amp;c=2") == 3
    assert ">Open it</a>" in html


def test_label_lines_become_one_facts_table():
    body = "<p>Intro</p><p><b>Application:</b> CRM<br><b>Ref. no.:</b> SCCA-1</p>"
    html = mail.layout("T", body)
    assert html.count("<table") == mail.layout("T", "<p>Intro</p>").count("<table") + 1
    assert ">Application</td>" in html and ">CRM</td>" in html
    assert ">Ref. no.</td>" in html and ">SCCA-1</td>" in html
    assert "<b>Application:</b>" not in html


def test_consecutive_fact_paragraphs_share_one_table():
    before = mail.layout("T", "<p><b>A:</b> 1</p><p><b>B:</b> 2</p>").count("<table")
    single = mail.layout("T", "<p><b>A:</b> 1<br><b>B:</b> 2</p>").count("<table")
    assert before == single


def test_a_heading_without_a_value_or_a_sentence_stays_a_paragraph():
    html = mail.layout("T", "<p><b>Within 5 km:</b></p><p>Press <b>Accept</b> now.</p>")
    assert "<b>Within 5 km:</b>" in html
    assert "Press <b>Accept</b> now." in html
    assert "—</td>" not in html


def test_plain_tags_get_the_body_style_and_links_the_brand_colour():
    html = mail.layout("T", '<p>a</p><ul><li>one</li></ul><a href="https://x.example">x</a>')
    assert f'<p style="{mail_layout.PARAGRAPH}">' in html
    assert f'<li style="{mail_layout.ITEM}">' in html
    assert f'<a style="{mail_layout.LINK}" href="https://x.example">' in html


def test_the_logo_travels_inside_the_message():
    provider = SimpleNamespace(from_name="BCM Tools", from_address="bcm@example.com")
    row = SimpleNamespace(
        subject="S", to=["a@example.com"], reply_to=None, html_body=mail.layout("T", "<p>x</p>")
    )
    message = mail._message(provider, row)
    images = [part for part in message.walk() if part.get_content_type() == "image/png"]
    assert len(images) == 1
    assert images[0]["Content-ID"] == "<bcm-logo>"
    assert images[0].get_content() == mail_layout.LOGO_PATH.read_bytes()
    assert message.get_body(("html",)).get_content().count("cid:bcm-logo") >= 1


def test_a_message_without_the_logo_reference_gets_no_attachment():
    provider = SimpleNamespace(from_name=None, from_address="bcm@example.com")
    row = SimpleNamespace(subject="S", to=["a@example.com"], reply_to=None, html_body="<p>x</p>")
    message = mail._message(provider, row)
    assert not [part for part in message.walk() if part.get_content_type() == "image/png"]


def test_long_repetitive_html_renders_without_backtracking():
    # Regression guard for ReDoS on unclosed tags or long repeated characters.
    payload = "<p><b>Label:</b> " + ("a" * 50_000) + "</p><p>" + ("a" * 50_000)
    html = mail.layout("T", payload)
    assert ">Label</td>" in html
    assert "aaaa" in html
