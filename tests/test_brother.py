from label_station.printers.brother import BrotherQLPrinter


def make(model="QL-700"):
    return BrotherQLPrinter("ql", "QL", {"model": model, "device": "tcp://127.0.0.1:9"}, "62")


def test_media_list_excludes_red_on_ql700():
    ids = {m.id for m in make().media_list()}
    assert {"62", "29", "12", "62x29", "29x90", "d24"} <= ids
    assert "62red" not in ids
    assert "102" not in ids  # QL-1050+ only


def test_red_available_on_ql800():
    assert "62red" in {m.id for m in make("QL-800").media_list()}


def test_media_from_status():
    p = make()
    assert p._media_from_status({"media_type": "Continuous length tape", "media_width": 62, "media_length": 0}) == "62"
    assert p._media_from_status({"media_type": "Die-cut labels", "media_width": 29, "media_length": 90}) == "29x90"
    assert p._media_from_status({"media_type": "No media", "media_width": 0, "media_length": 0}) is None


def test_status_parsing_from_real_reply():
    # captured from the QL-700 with a 62mm continuous roll loaded
    raw = bytes.fromhex("80204234350000000000 3e0a0000150000000000000000000000000000000000".replace(" ", ""))
    from label_station.printers.brother import _parse

    st = make()._to_status(_parse(raw))
    assert st.ready and st.media_id == "62" and not st.errors


def test_build_instructions(service):
    label = service.render("text", {"text": "Hi"}, "virtual", "29x90")
    data = make().build_instructions([label.raster()], label.media, cut=True)
    assert data.startswith(b"\x00" * 200)
    assert data.endswith(b"\x1a")  # print with feed
