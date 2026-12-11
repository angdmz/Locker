import argparse
import json
import sys
from pathlib import Path

from locker import image_wm as wm


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="protect", description="Embed a message into an image.")
    p.add_argument("input", help="image file")
    p.add_argument("message", help="message to embed (UTF-8 text, e.g. a JSON string)")
    p.add_argument("-o", "--output", help="output file (default: <input>_protected.jpg)")
    p.add_argument("--quality", type=int, default=95)
    a = p.parse_args(argv)
    src = Path(a.input)
    dst = Path(a.output) if a.output else src.with_name(f"{src.stem}_protected.jpg")
    message = a.message.encode("utf-8")
    try:
        data = wm.protect(src.read_bytes(), wm.key_from_env(), message, quality=a.quality)
    except ValueError as e:
        h, w = wm.load(src).shape[:2]
        sys.exit(f"{e} (capacity for this image: {wm.capacity(h, w)} bytes)")
    dst.write_bytes(data)
    print(json.dumps({"output": str(dst), "message_bytes": len(message)}))


if __name__ == "__main__":
    main()
