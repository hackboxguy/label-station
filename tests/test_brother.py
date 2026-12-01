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


def _usb_printer(tmp_path, monkeypatch, attached=True):
    from label_station.printers import brother

    monkeypatch.setattr(brother, "brother_on_usb", lambda: attached)
    return BrotherQLPrinter("ql", "QL", {"model": "QL-700", "device": f"file://{tmp_path}/brother-ql"}, "62")


def test_status_in_use_by_cups(tmp_path, monkeypatch):
    # device node gone (CUPS detached usblp) but the printer is still on USB
    st = _usb_printer(tmp_path, monkeypatch).status(max_age=0)
    assert st.online and st.busy and not st.ready and "another print job" in st.message


def test_status_unplugged(tmp_path, monkeypatch):
    st = _usb_printer(tmp_path, monkeypatch, attached=False).status(max_age=0)
    assert not st.online and "not found" in st.message


def test_print_waits_for_other_job_then_gives_up(tmp_path, monkeypatch, service):
    p = _usb_printer(tmp_path, monkeypatch)
    p.in_use_wait = 0.6
    label = service.render("text", {"text": "x"}, "virtual", "62")
    result = p.print([label.raster()], p.get_media("62"))
    assert not result.ok and "another print job" in result.message


def test_brother_on_usb_reads_sysfs(tmp_path):
    from label_station.printers.brother import brother_on_usb

    (tmp_path / "1-1.1").mkdir()
    (tmp_path / "1-1.1" / "idVendor").write_text("04f9\n")
    (tmp_path / "usb1").mkdir()
    assert brother_on_usb(str(tmp_path))
    assert not brother_on_usb(str(tmp_path / "nope"))
