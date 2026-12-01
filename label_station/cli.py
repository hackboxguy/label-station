"""Command line interface.

    label-station serve                      # start the web app (default)
    label-station status                     # printer status
    label-station templates                  # list templates and their fields
    label-station print device hostname=nas-01 mac=aa:bb:cc:dd:ee:ff [--media 29] [--copies 2]
    label-station preview text text=Hello -o hello.png
    label-station print image image=logo.png caption="Workshop"
"""
from __future__ import annotations

import argparse
import json
import sys

from .config import load_config


def _kv(pairs: list[str]) -> dict[str, str]:
    data = {}
    for p in pairs:
        if "=" not in p:
            raise SystemExit(f"expected key=value, got '{p}'")
        k, v = p.split("=", 1)
        data[k] = v.replace("\\n", "\n")
    return data


def _upload_image_files(service, template_id: str, data: dict[str, str]) -> None:
    """image=path/to/logo.png -> store the file and use its image id."""
    from pathlib import Path

    from .templates import get_template

    try:
        fields = get_template(template_id).fields
    except ValueError:
        return
    for f in fields:
        value = data.get(f.name)
        if f.type == "image" and value and Path(value).is_file():
            data[f.name] = service.images.save(Path(value).read_bytes())["id"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="label-station", description="Self-hosted label printing station")
    ap.add_argument("-c", "--config", help="config file (default: $LABEL_STATION_CONFIG or ./config.yaml)")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="run the web app")
    s.add_argument("--host")
    s.add_argument("--port", type=int)

    sub.add_parser("status", help="show printer status")
    sub.add_parser("templates", help="list label templates")

    for name in ("print", "preview"):
        p = sub.add_parser(name, help=f"{name} a label")
        p.add_argument("template")
        p.add_argument("fields", nargs="*", help="key=value pairs")
        p.add_argument("-p", "--printer")
        p.add_argument("-m", "--media")
        p.add_argument("--orientation", default="auto", choices=["auto", "banner", "across"])
        p.add_argument("--length", type=float, help="label length in mm (continuous rolls)")
        if name == "print":
            p.add_argument("-n", "--copies", type=int, default=1)
        else:
            p.add_argument("-o", "--output", default="label.png")

    args = ap.parse_args(argv)
    config = load_config(args.config)
    cmd = args.cmd or "serve"

    if cmd == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(config), host=getattr(args, "host", None) or config.host, port=getattr(args, "port", None) or config.port)
        return 0

    from .service import LabelService

    service = LabelService(config)
    if cmd == "status":
        for p in service.printers.values():
            st = p.status(max_age=0)
            media = p.get_media(st.media_id).name if st.media_id else "-"
            state = "ready" if st.ready else ("offline" if not st.online else "error")
            print(f"{p.id:12} {p.name:28} {state:8} media: {media:24} {st.message}")
        return 0
    if cmd == "templates":
        from .templates import all_templates

        for t in all_templates():
            fields = ", ".join(f.name + ("*" if f.required else "") for f in t.fields)
            print(f"{t.id:10} {t.name:20} {fields}")
        return 0

    data = _kv(args.fields)
    try:
        _upload_image_files(service, args.template, data)
        if cmd == "preview":
            label = service.render(args.template, data, args.printer, args.media, args.orientation, args.length)
            label.design.save(args.output)
            print(f"wrote {args.output} ({label.size_mm[0]} x {label.size_mm[1]} mm on {label.media.name})")
            return 0
        label, result, job_id = service.print(
            args.template, data, args.printer, args.media, args.orientation, args.length, args.copies
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"ok": result.ok, "message": result.message, "job_id": job_id, "media": label.media.id}))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
