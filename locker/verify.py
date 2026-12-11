import argparse
import json
import sys
from pathlib import Path

from locker import image_wm as wm


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="verify", description="Extract the embedded message from an image.")
    p.add_argument("input", help="image file")
    a = p.parse_args(argv)
    r = wm.verify(Path(a.input).read_bytes(), wm.key_from_env())
    text = None
    if r.message is not None:
        try:
            text = r.message.decode("utf-8")
        except UnicodeDecodeError:
            pass
    print(json.dumps({"valid": r.valid, "message": text,
                      "message_hex": r.message.hex() if r.message is not None else None,
                      "confidence": round(r.confidence, 3), "ecc_used": round(r.ecc_used, 3)},
                     ensure_ascii=False))
    sys.exit(0 if r.valid else 1)


if __name__ == "__main__":
    main()
