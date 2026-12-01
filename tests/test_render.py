import datetime as dt

import pytest

from label_station.media import make_canvas
from label_station.templates import all_templates, get_template
from label_station.templates.base import normalize_mac

from .conftest import SAMPLES

MEDIA = ["62", "29", "12", "62x29", "29x90", "d24"]


def test_every_template_has_a_sample():
    assert {t.id for t in all_templates()} == set(SAMPLES)


@pytest.mark.parametrize("media_id", MEDIA)
@pytest.mark.parametrize("template_id", sorted(SAMPLES))
def test_render_fits_media(service, template_id, media_id):
    label = service.render(template_id, SAMPLES[template_id], "virtual", media_id)
    media = label.media
    raster = label.raster()
    assert raster.width == media.across_dots
    if media.continuous:
        assert media.min_length_dots <= raster.height <= media.max_length_dots
    else:
        assert raster.height == media.along_dots
    # something was actually drawn, and it is pure black/white
    assert {c for _, c in label.design.getcolors()} == {0, 255}


@pytest.mark.parametrize("orientation", ["banner", "across"])
def test_orientation_and_length(service, orientation):
    label = service.render("text", {"text": "Hi"}, "virtual", "62", orientation, length_mm=40)
    assert label.canvas.rotated == (orientation == "banner")
    assert abs(label.raster().height - round(40 * 300 / 25.4)) <= 1


def test_cable_flag_is_always_banner(service):
    label = service.render("cable", SAMPLES["cable"], "virtual", "62", "across")
    assert label.canvas.rotated


def test_required_field():
    with pytest.raises(ValueError, match="required"):
        get_template("serial").clean({"serial": "  "})


def test_food_use_by_from_days():
    d = get_template("food").clean({"item": "Soup", "made": "2026-01-01", "days": "30"})
    assert d["use_by"] == "2026-01-31"
    d = get_template("food").clean({"item": "Soup"})
    assert d["made"] == dt.date.today().isoformat()


def test_wifi_payload_escaping():
    t = get_template("wifi")
    d = t.clean({"ssid": "Home;Net", "password": 'p:a,"ss\\'})
    assert t.payload(d) == 'WIFI:T:WPA;S:Home\\;Net;P:p\\:a\\,\\"ss\\\\;;'
    d = t.clean({"ssid": "Open", "password": "x", "security": "nopass", "hidden": "true"})
    assert t.payload(d) == "WIFI:T:nopass;S:Open;H:true;;"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("dca632010203", "DC:A6:32:01:02:03"),
        ("dc-a6-32-01-02-03", "DC:A6:32:01:02:03"),
        ("dca6.3201.0203", "DC:A6:32:01:02:03"),
        ("not a mac", "not a mac"),
    ],
)
def test_normalize_mac(raw, expected):
    assert normalize_mac(raw) == expected


def test_select_validation():
    with pytest.raises(ValueError):
        get_template("device").clean({"qr": "bogus"})


def test_die_cut_canvas(service):
    media = service.printer("virtual").get_media("29x90")
    c = make_canvas(media)
    assert (c.width, c.height, c.rotated) == (991, 306, True)
    media = service.printer("virtual").get_media("62x29")
    c = make_canvas(media)
    assert (c.width, c.height, c.rotated) == (696, 271, False)


def test_pack_lines_merges_rows_on_short_labels():
    from label_station.render import Line, pack_lines

    lines = [Line("host", "bold"), Line("a"), Line("b"), Line("c"), Line("d")]
    assert [ln.text for ln in pack_lines(lines, box_h=700)] == ["host", "a", "b", "c", "d"]
    packed = pack_lines(lines, box_h=92)  # 12mm tape, ~7.8mm inner height
    assert len(packed) < 5 and packed[0].text == "host"
    assert "a  ·  b" in packed[1].text
    assert [ln.text for ln in pack_lines(lines, box_h=30)] == ["host  ·  a  ·  b  ·  c  ·  d"]
