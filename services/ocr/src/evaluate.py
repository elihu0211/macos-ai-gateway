"""Compare the architectures on your own documents before trusting the defaults.

    python evaluate.py labels.jsonl          # one {"image": "page.png", "text": "full ground truth"} per line

For each of pp-ocr, the dual read and the cascade it prints the character error rate (NFKC, spaces
removed), the lines left for review and the seconds per image; with --full-page also the full model
reading the whole page.

    python evaluate.py labels.jsonl --quality

What the `quality` of a result says of your pages, against how well pp-ocr read them: the pages with each
defect and their error rate, and where your pages lie between the limits. The limits were found on pages
made worse on purpose (docs/en/ocr-evaluation.md, "Image quality"); this shows whether they hold for yours.
Numbers only: no name of a file and nothing that was read is printed.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[3] / "lib")]
from config import Config, load_config  # noqa: E402
from pipeline import quality  # noqa: E402
from pipeline.arbiter import finalise  # noqa: E402
from pipeline.dual_read_engine import DualReadEngine  # noqa: E402
from pipeline.preprocess.stages.lighting import full_range  # noqa: E402
from trainer_ctc import character_errors, load_rgb, read_manifest  # noqa: E402

Graded = tuple[dict | None, int, int]  # the quality of a page, the characters read wrong, the characters on it


def as_read(came, config: Config):
    """The page as the service hands it to an engine: a faded or dark one with its levels spread out."""
    return full_range(came) if config.preprocess.full_range else came


def quality_summary(pages: Sequence[Graded], limits: Mapping[str, tuple[float, float]]) -> list[str]:
    """The lines --quality prints."""
    def rate(part: Sequence[tuple[int, int]]) -> str:
        total = sum(characters for _, characters in part)
        return f"{len(part):5}  {100 * sum(errors for errors, _ in part) / max(1, total):6.2f}%"

    graded = [(found, (errors, characters)) for found, errors, characters in pages if found]
    named = sorted({defect for found, _ in graded for defect in found["defects"]})
    rows = [("all", [(errors, characters) for _, errors, characters in pages]),
            ("no defect named", [counts for found, counts in graded if not found["defects"]]),
            *((defect, [counts for found, counts in graded if defect in found["defects"]]) for defect in named),
            ("nothing found on it", [(errors, characters) for found, errors, characters in pages if not found])]
    out = [f"{'pages':20} {'n':>5}  {'CER':>7}", *(f"{name:20} {rate(part)}" for name, part in rows if part), "",
           f"{'measure':12} {'lowest':>8} {'median':>8} {'highest':>8}   no loss up to   clearly worse from"]
    for name, (fine, poor) in limits.items():
        values = sorted(found[name] for found, _ in graded if found[name] is not None)
        if values:
            out.append(f"{name:12} {values[0]:8.3f} {values[len(values) // 2]:8.3f} {values[-1]:8.3f}"
                       f"   {fine:13.3f}   {poor:17.3f}")
    return out


def graded(rows: list[dict], config: Config) -> list[Graded]:
    """pp-ocr over the pages, as the service reads and grades them."""
    engine = DualReadEngine(config)
    pages = []
    for row in rows:
        came = load_rgb(row["image"])
        result = engine.read_single(as_read(came, config))
        found = quality.measure(came, result["lines"], "pp-ocr", config.preprocess.full_range)
        text = "".join(line["text"] for line in result["lines"])
        pages.append((found, character_errors(text, row["text"]), len("".join(row["text"].split()))))
    return pages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("labels", type=Path)
    parser.add_argument("--full-page", action="store_true")
    parser.add_argument("--quality", action="store_true")
    args = parser.parse_args()
    config = load_config()
    rows = read_manifest(args.labels)
    if args.quality:
        limits = quality.limits_for("pp-ocr", config.preprocess.full_range)
        print("\n".join(quality_summary(graded(rows, config), limits)))
        return
    from recognizers.sikadeer_full_reader import SikaDeerFullReader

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
            image = as_read(load_rgb(row["image"]), config)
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
