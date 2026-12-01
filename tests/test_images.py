import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from label_station.api import create_app
from label_station.images import ImageError, ImageStore
from label_station.render import looks_like_photo, picture_bw, trim_white

from .conftest import LOGO, LOGO_ID


def png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_store_normalises_and_dedupes(tmp_path):
    store = ImageStore(tmp_path)
    a = store.save(LOGO)
    assert a == {"id": LOGO_ID, "width": 300, "height": 200}
    assert store.save(LOGO)["id"] == a["id"]
    img = store.open(a["id"])
    assert img.mode == "L"
    assert img.getpixel((0, 0)) == 255  # transparent background became white
    assert img.getpixel((100, 30)) < 50  # the ring is black


def test_store_rejects_bad_input(tmp_path):
    store = ImageStore(tmp_path)
    with pytest.raises(ImageError):
        store.save(b"not an image")
    with pytest.raises(ImageError):
        store.save(b"")
    with pytest.raises(ImageError):
        store.path("../../etc/passwd")
    with pytest.raises(ImageError):
        store.open("0123456789abcdef")


def test_store_limits_size(tmp_path):
    big = Image.new("L", (5000, 1000), 255)
    info = ImageStore(tmp_path).save(png(big))
    assert max(info["width"], info["height"]) == 2000


def test_picture_conversion():
    gradient = Image.linear_gradient("L").resize((200, 100))
    assert looks_like_photo(gradient)
    logo = Image.open(io.BytesIO(LOGO)).convert("L")
    assert not looks_like_photo(trim_white(logo))
    for mode in ("logo", "photo"):
        out = picture_bw(gradient, 120, 60, mode)
        assert out.size == (120, 60)
        assert {c for _, c in out.getcolors()} <= {0, 255}
    # darker setting -> more black in logo mode
    light = picture_bw(gradient, 120, 60, "logo", 30).histogram()[0]
    dark = picture_bw(gradient, 120, 60, "logo", 80).histogram()[0]
    assert dark > light


def test_trim_white():
    img = Image.new("L", (100, 100), 255)
    img.paste(0, (40, 30, 60, 50))
    assert trim_white(img).size == (20, 20)


@pytest.mark.parametrize("position", ["right", "below"])
@pytest.mark.parametrize("media_id", ["62", "29", "62x29", "d24"])
def test_image_label_layouts(service, position, media_id):
    label = service.render("image", {"image": LOGO_ID, "caption": "Workshop", "caption_position": position}, "virtual", media_id)
    r = label.raster()
    assert r.width == label.media.across_dots
    assert {c for _, c in label.design.getcolors()} == {0, 255}


def test_image_label_shape_follows_picture(service):
    # no caption on a continuous roll: the label's proportions follow the (trimmed) logo
    wide = service.render("image", {"image": LOGO_ID}, "virtual", "62", "across")
    w, h = wide.design.size
    assert 1.2 < w / h < 1.8  # logo content is 260 x 160 after trimming


def test_image_options(service):
    plain = service.render("image", {"image": LOGO_ID, "mode": "logo"}, "virtual", "62x29").design
    inverted = service.render("image", {"image": LOGO_ID, "mode": "logo", "invert": True}, "virtual", "62x29").design
    assert inverted.histogram()[0] > plain.histogram()[0]
    rotated = service.render("image", {"image": LOGO_ID, "rotate": "90"}, "virtual", "62", "across").design
    assert rotated.size[1] > plain.size[1]


def test_image_field_validation():
    from label_station.templates import get_template

    with pytest.raises(ValueError, match="required"):
        get_template("image").clean({})
    with pytest.raises(ValueError, match="image id"):
        get_template("image").clean({"image": "../x"})


@pytest.fixture
def client(config):
    return TestClient(create_app(config))


def test_upload_preview_print_reprint(client):
    r = client.post("/api/images", content=LOGO, headers={"content-type": "image/png"})
    assert r.status_code == 200 and r.json()["id"] == LOGO_ID
    thumb = client.get(f"/api/images/{LOGO_ID}")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/png"
    assert client.get("/api/images/0123456789abcdef").status_code == 404
    assert client.post("/api/images", content=b"junk").status_code == 400

    body = {"template": "image", "data": {"image": LOGO_ID, "caption": "Hi"}, "media": "62"}
    assert client.post("/api/preview", json=body).status_code == 200
    r = client.post("/api/print", json=body)
    assert r.status_code == 200, r.text
    job = client.get("/api/history").json()[0]
    assert job["title"] == "Hi" and job["data"]["image"] == LOGO_ID
    assert client.post(f"/api/history/{job['id']}/reprint").json()["ok"]


def test_cli_uploads_image_file(tmp_path, config, monkeypatch):
    import yaml

    from label_station import cli

    logo = tmp_path / "logo.png"
    logo.write_bytes(LOGO)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"data_dir": str(tmp_path / "d"), "printers": [
        {"id": "v", "driver": "virtual", "emulate": "QL-700", "default_media": "62"}]}))
    out = tmp_path / "out.png"
    assert cli.main(["-c", str(cfg), "preview", "image", f"image={logo}", "caption=CLI", "-o", str(out)]) == 0
    assert out.exists()
