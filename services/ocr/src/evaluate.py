"""Compare the architectures on your own documents before trusting the defaults.

    python evaluate.py labels.jsonl          # one {"image": "page.png", "text": "full ground truth"} per line

For each of pp-ocr, the dual read and the cascade it prints the character error rate (NFKC, spaces
removed), the lines left for review and the seconds per image; with --full-page also the full model
reading the whole page.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[3] / "lib")]
from config import load_config  # noqa: E402
from pipeline.arbiter import finalise  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from trainer_ctc import character_errors, load_rgb, read_manifest  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("labels", type=Path)
    parser.add_argument("--full-page", action="store_true")
    args = parser.parse_args()
    from recognizers.sikadeer_full_reader import SikaDeerFullReader

    config = load_config()
    rows = read_manifest(args.labels)
    full = SikaDeerFullReader(config.models.sikadeer_full, config.full.device, config.full.threads)
    cascade = DualReadEngine(config, full.read_lines)

    def plain(result: dict) -> str:
        return "".join(line["text"] for line in result["lines"])

    methods = {"pp-ocr": lambda image: (plain(r := cascade.read_single(image)), 0, len(r["lines"])),
               "dual read": lambda image: (plain(r := finalise(cascade.first_pass(image)[0])), r["review"], len(r["lines"])),
               "cascade": lambda image: (plain(r := cascade.read(image)), r["review"], len(r["lines"]))}
    if args.full_page:
        methods["full page"] = lambda image: (full.read(image)["text"], 0, 0)
    for name, method in methods.items():
        errors = total = review = lines = 0
        seconds = 0.0
        for row in rows:
            image = load_rgb(row["image"])
            started = time.perf_counter()
            text, marked, count = method(image)
            seconds += time.perf_counter() - started
            errors += character_errors(text, row["text"])
            total += len("".join(row["text"].split()))
            review += marked
            lines += count
        note = f"{review}/{lines} lines for review" if name in ("dual read", "cascade") else ""
        print(f"{name:10} CER {100 * errors / max(1, total):6.2f}%  {seconds / len(rows):6.2f}s/image  {note}")


if __name__ == "__main__":
    main()
