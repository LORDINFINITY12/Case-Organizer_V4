"""Tests for the optional "Page 1 of 3" numbering on letterhead documents."""

from __future__ import annotations

import io

import pytest

pytest.importorskip("reportlab")
pytest.importorskip("pypdf")
pytest.importorskip("PIL")

from tests.test_letterhead import _make_content_pdf, _store_letterhead

CSRF = {"X-CSRF-Token": "test-csrf-token"}
MM = 72.0 / 25.4


def _letterhead(path):
    """Like the firm's own: a rule at 17-19 mm, address lines in both corners
    down to 7 mm, nothing under the rule in the centre."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1240, 1754), "white")
    d = ImageDraw.Draw(img)
    px = 1754 / 297.0

    def box(x0, x1, low, high):
        d.rectangle([x0 * px, (297 - high) * px, x1 * px, (297 - low) * px], fill=(20, 20, 20))
    box(18, 192, 262, 285)      # header
    box(18, 192, 17, 19)        # footer rule
    box(18, 70, 7, 14)          # address, bottom left
    box(140, 192, 7, 14)        # contact, bottom right
    img.save(str(path))
    return path


def _labels(pdf_bytes):
    """[(text, x, y)] of the page label on each page, in points."""
    from pypdf import PdfReader
    out = []
    for page in PdfReader(io.BytesIO(pdf_bytes)).pages:
        found = []

        def visit(text, cm, tm, font, size):
            if text.strip().startswith("Page "):
                found.append((text.strip(), tm[4] * cm[0] + cm[4], tm[5] * cm[3] + cm[5]))
        page.extract_text(visitor_text=visit)
        assert len(found) <= 1
        out.append(found[0] if found else None)
    return out


@pytest.fixture()
def lid(db, tmp_path, monkeypatch):
    return _store_letterhead(db, tmp_path / "fs", monkeypatch, _letterhead)


def _centre_footer(path):
    """All the details in the middle of the footer, both corners empty."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1240, 1754), "white")
    px = 1754 / 297.0
    ImageDraw.Draw(img).rectangle([60 * px, (297 - 16) * px, 150 * px, (297 - 7) * px], fill=(20, 20, 20))
    img.save(str(path))
    return path


class TestPositions:
    def test_corners_are_the_moderate_margins_on_every_letterhead(self, app, db, tmp_path, monkeypatch):
        from app import _add_page_numbers, _apply_letterhead_to_pdf, _resolve_letterhead_path
        spots = []
        for maker in (None, _letterhead, _centre_footer):
            src = _make_content_pdf(1)
            if maker:
                lid = _store_letterhead(db, tmp_path / "fs", monkeypatch, maker,
                                        disk_name=f"{maker.__name__}.png")
                src = _apply_letterhead_to_pdf(src, _resolve_letterhead_path(lid))
            data = src.getvalue()
            spots.append([_labels(_add_page_numbers(io.BytesIO(data), p).getvalue())[0][1:]
                          for p in ("left", "center", "right")])
        assert spots[0] == spots[1] == spots[2]
        assert spots[0][0][0] == pytest.approx(19.1 * MM, abs=1)
        assert all(y == pytest.approx(10 * MM, abs=1) for _, y in spots[0])

    def test_taken_positions_are_reported(self, app, db, tmp_path, monkeypatch):
        from app import _page_number_covers_artwork
        def taken(maker):
            lid = _store_letterhead(db, tmp_path / "fs", monkeypatch, maker,
                                    disk_name=f"{maker.__name__}.png")
            return [p for p in ("left", "center", "right") if _page_number_covers_artwork(lid, p)]
        assert taken(_letterhead) == ["left", "right"]
        assert taken(_centre_footer) == ["center"]


class TestNumbering:
    def test_every_page_is_numbered_out_of_the_total(self, app, db):
        from app import _add_page_numbers
        got = _labels(_add_page_numbers(_make_content_pdf(3), "center").getvalue())
        assert [g[0] for g in got] == ["Page 1 of 3", "Page 2 of 3", "Page 3 of 3"]

    @pytest.mark.parametrize("value", ["", None, "middle", "off"])
    def test_off_leaves_the_document_untouched(self, app, db, value):
        from app import _add_page_numbers
        src = _make_content_pdf(2)
        before = src.getvalue()
        assert _add_page_numbers(src, value).getvalue() == before

    def test_positions_land_left_centre_right(self, app, db):
        from app import _add_page_numbers
        x = {p: _labels(_add_page_numbers(_make_content_pdf(1), p).getvalue())[0][1]
             for p in ("left", "center", "right")}
        assert x["left"] == pytest.approx(19.1 * MM, abs=1)
        assert x["left"] < x["center"] < x["right"] < 595 - 19.1 * MM

    def test_page_origin_other_than_zero(self, app, db):
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject
        from app import _add_page_numbers
        w = PdfWriter(clone_from=PdfReader(_make_content_pdf(1)))
        box = RectangleObject((100, 200, 100 + 595, 200 + 842))
        w.pages[0].mediabox = box
        w.pages[0].cropbox = box
        buf = io.BytesIO()
        w.write(buf)
        _, x, y = _labels(_add_page_numbers(buf, "left").getvalue())[0]
        assert x == pytest.approx(100 + 19.1 * MM, abs=1)
        assert y == pytest.approx(200 + 10 * MM, abs=1)

    def test_rotated_page_is_numbered_as_it_is_read(self, app, db):
        from pypdf import PdfReader, PdfWriter
        from app import _add_page_numbers
        w = PdfWriter(clone_from=PdfReader(_make_content_pdf(1)))
        w.pages[0].rotate(90)
        buf = io.BytesIO()
        w.write(buf)
        out = _add_page_numbers(buf, "center").getvalue()
        page = PdfReader(io.BytesIO(out)).pages[0]
        assert page.rotation == 0 and page.cropbox.width > page.cropbox.height
        assert _labels(out)[0][2] == pytest.approx(10 * MM, abs=1)


class TestLetterheadPage:
    def _stamp(self, client, pages=2, **form):
        return client.post("/letterhead/stamp", headers=CSRF, content_type="multipart/form-data",
                           data={"file": (_make_content_pdf(pages), "letter.pdf"), **form})

    def test_stamps_numbers_on_the_letterhead(self, auth_client, lid):
        r = self._stamp(auth_client, letterhead_id=str(lid), page_numbers="center")
        assert r.status_code == 200
        assert [g[0] for g in _labels(r.data)] == ["Page 1 of 2", "Page 2 of 2"]

    def test_unticked_is_not_numbered(self, auth_client, lid):
        r = self._stamp(auth_client, letterhead_id=str(lid), page_numbers="")
        assert _labels(r.data) == [None, None]

    def test_numbers_without_a_letterhead(self, auth_client, db):
        assert _labels(self._stamp(auth_client, page_numbers="right").data)[1][0] == "Page 2 of 2"

    def test_info_endpoint(self, auth_client, lid):
        d = auth_client.get(f"/api/letterheads/{lid}/page-numbers").get_json()
        assert d["taken"] == ["left", "right"]
        # The footer is taller than the number, so the usual margin still does.
        listed = auth_client.get("/api/letterheads").get_json()["letterheads"]
        assert d["bottom_cm"] == next(x for x in listed if x["id"] == lid)["margins"]["bottom_cm"]

    @pytest.mark.parametrize("url", ["/letterhead", "/legal-notice"])
    def test_control_is_on_both_pages(self, auth_client, url):
        body = auth_client.get(url).get_data(as_text=True)
        assert '<input type="checkbox" id="pn-enabled" />' in body      # off to begin with
        # Sits in the PDF card, under the drop box and above the buttons.
        assert body.index('class="dropzone"') < body.index('id="page-numbers"') < body.index('class="ln-actions"')


class TestLegalNotice:
    NOTICE = {"recipient_name": "A. Person", "address_line1": "1 Road",
              "notice_number": "1/LN/26", "notice_date": "25-12-2026"}

    def test_notice_is_numbered_only_when_asked(self, app, lid):
        from app import generate_legal_notice_pdf
        src = _make_content_pdf(3).getvalue()
        on = generate_legal_notice_pdf(src, {**self.NOTICE, "letterhead_id": lid, "page_numbers": "center"})
        off = generate_legal_notice_pdf(src, {**self.NOTICE, "letterhead_id": lid})
        assert [g[0] for g in _labels(on.getvalue())] == [f"Page {n} of 3" for n in (1, 2, 3)]
        assert _labels(off.getvalue()) == [None, None, None]

    def test_live_margins_do_not_change(self, auth_client, lid):
        def bottom(pos):
            return auth_client.post("/api/legal-notices/margins", headers=CSRF, json={
                **self.NOTICE, "letterhead_id": lid, "page_numbers": pos}).get_json()["bottom_cm"]
        assert bottom("") == bottom("center") == bottom("left") == bottom("right")
