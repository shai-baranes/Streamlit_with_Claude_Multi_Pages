import hashlib
import sys
from pathlib import Path

WHEEL = "streamlit_aggrid-1.2.1.post2-py3-none-any.whl"
EXPECTED = "a812274e69bc6dcdebdd390c2eca7d0502e90420b869d4abf9d74ca3af47bc51"
PART_SIZE = 512 * 1024
PARTS = Path("wheel_parts")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def split():
    data = Path(WHEEL).read_bytes()
    if sha256(data) != EXPECTED:
        sys.exit("The downloaded wheel already differs from PyPI. Download it again.")

    PARTS.mkdir(exist_ok=True)
    manifest = []
    for number, offset in enumerate(range(0, len(data), PART_SIZE), start=1):
        chunk = data[offset:offset + PART_SIZE]
        name = f"part-{number:03d}.bin"
        (PARTS / name).write_bytes(chunk)
        manifest.append(f"{sha256(chunk)}  {name}")

    (PARTS / "checksums.txt").write_text("\n".join(manifest) + "\n", encoding="ascii")
    print(f"Original wheel verified. Copy wheel_parts ({len(manifest)} parts) and this script.")


def join():
    data = bytearray()
    for line in (PARTS / "checksums.txt").read_text(encoding="ascii").splitlines():
        expected, name = line.split()
        path = PARTS / name
        if not path.is_file():
            sys.exit(f"Missing part. Recopy {name}.")
        chunk = path.read_bytes()
        if sha256(chunk) != expected:
            sys.exit(f"Checksum mismatch. Recopy {name}.")
        data.extend(chunk)

    if sha256(data) != EXPECTED:
        sys.exit("Combined checksum differs from PyPI. Recopy checksums.txt and verify the parts.")

    Path(WHEEL).write_bytes(data)
    if sha256(Path(WHEEL).read_bytes()) != EXPECTED:
        sys.exit("The wheel changed when written to disk. Check the destination storage.")
    print(f"Verified {WHEEL} on disk ({len(data):,} bytes).")


if sys.argv[1:] == ["split"]:
    split()
elif sys.argv[1:] == ["join"]:
    join()
else:
    sys.exit("Usage: wheel_transfer.py split | join")