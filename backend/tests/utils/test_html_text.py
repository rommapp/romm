import time

import pytest

from utils.html_text import html_to_text


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        ("", ""),
        ("  Plain summary.  ", "Plain summary."),
        ("Line one\nLine two", "Line one\nLine two"),
        ("Tom &quot;Big&quot; Jones &amp; co", 'Tom "Big" Jones & co'),
        ("<p>One.</p>\n<p>Two<br/>three</p>", "One.\n\nTwo\nthree"),
        ("<b>Bold</b> and <i>italic</i>", "Bold and italic"),
        ('<a href="https://x">link</a> text', "link text"),
        ("<ul><li>a</li><li>b</li></ul><p>after</p>", "• a\n• b\n\nafter"),
        ("<p>a</p><p></p><p></p><p>b</p>", "a\n\nb"),
        (
            "<table><tr><td>Single player</td><td>Co-op</td></tr>"
            "<tr><th>A</th><th>B</th></tr></table>",
            "Single player Co-op\nA B",
        ),
        (
            "<ul><li><p>Save Hyrule</p></li><li>\n  <p>Again</p></li></ul>",
            "• Save Hyrule\n\n• Again",
        ),
        ("<script>alert(1)</script>Safe", "Safe"),
        (
            '<video muted loop><source src="https://x/clip.mp4" type="video/mp4">'
            "</video><br>\nIntro<h4>Story</h4>Text",
            "Intro\n\nStory\n\nText",
        ),
        ('<iframe src="https://x"><p>fallback</p></iframe>After', "After"),
        ('<p>Intro</p><iframe src="https://x" /><p>Story</p>', "Intro\n\nStory"),
        ('<p>Intro</p><video src="clip.mp4"/><p>Story</p>', "Intro\n\nStory"),
        ('<p>Intro</p><video src="clip.mp4"><p>Story</p>', "Intro\n\nStory"),
        ("Non&nbsp;breaking", "Non breaking"),
        (
            "<p>\r\nIntro\r\n</p>\r\n<p>\r\n&nbsp;\r\n</p>\r\n\r\n"
            '<p>\r\n<img src="https://x/a.jpg">\r\n</p>\r\n<h3>Story</h3>',
            "Intro\n\nStory",
        ),
        ("One. \r\n \r\nTwo.", "One.\n\nTwo."),
        ("Goals:\n  - Escape\n  - Survive", "Goals:\n  - Escape\n  - Survive"),
    ],
)
def test_html_to_text(value: str | None, expected: str):
    assert html_to_text(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "Press <Start> to begin",
        "1 < 2 and 3 > 2",
        "Enter <Your Name> here",
        "Ends with <unterminated",
    ],
)
def test_html_to_text_keeps_literal_angle_brackets(value: str):
    assert html_to_text(value) == value


def test_a_long_run_of_spaces_takes_linear_time():
    start = time.monotonic()
    assert html_to_text("a" + " " * 200_000 + "b").startswith("a")
    assert time.monotonic() - start < 2


def test_trailing_spaces_are_dropped_from_each_line():
    assert html_to_text("one \t <br>two") == "one\ntwo"
