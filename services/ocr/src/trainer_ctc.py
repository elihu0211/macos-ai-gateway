"""Stage 5: CTC fine-tuning on your own line crops. CPU by default.

Manifest (the format of the official SikaDeer-Flash finetune.py): one JSON object per line,
    {"image": "crops/0001.png", "text": "第一條　本法所稱", "vertical": false}
Paths are relative to the manifest. Each image holds ONE text line.

    python trainer_ctc.py sikadeer --train train.jsonl --valid valid.jsonl --out runs/my-flash
    python trainer_ctc.py ppocr    --train train.jsonl --valid valid.jsonl --out runs/my-ppocr

`sikadeer` trains in PyTorch and writes a model folder; to use it set models.sikadeer to that folder and
recognizer.b_backend to torch. It needs model.safetensors (FETCH_TRAINING=1 services/ocr/fetch.sh).

`ppocr`: the shipped ONNX file cannot be trained. This writes PaddleOCR label files and prints the training
command to run in a PaddleOCR checkout.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[3] / "lib")]
from config import load_config  # noqa: E402
from pipeline.arbiter import align, normal  # noqa: E402


def read_manifest(path: Path) -> list[dict]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            image = Path(row["image"])
            rows.append({"image": image if image.is_absolute() else path.parent / image,
                         "text": str(row["text"]), "vertical": bool(row.get("vertical"))})
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            raise ValueError(f"{path}:{number}: needs a JSON object with image and text ({error})") from error
    if not rows:
        raise ValueError(f"{path} has no lines")
    return rows


def load_rgb(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"cannot read image {path}")
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def character_errors(read: str, truth: str) -> int:
    a, b = "".join(normal(read).split()), "".join(normal(truth).split())
    return sum(i is None or j is None or a[i] != b[j] for i, j in align(a, b))


def train_sikadeer(args: argparse.Namespace) -> None:
    import torch
    from safetensors.torch import save_model

    from recognizers.sikadeer_flash_reader import fit, load_torch, read_json, to_tensor

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    source = Path(args.model or load_config().models.sikadeer)
    charset = list(read_json(source, "charset.json"))
    classes = {character: i + 1 for i, character in enumerate(charset)}
    model = load_torch(source, len(charset) + 1)
    train, valid = read_manifest(args.train), read_manifest(args.valid)
    dropped = sum(c not in classes for row in train for c in row["text"] if not c.isspace())
    print(f"train {len(train)} lines, valid {len(valid)}; {dropped} characters outside the character set are ignored")

    trainable = [model.ctc]
    if args.part == "top":
        trainable += [*model.encoder.blocks[-4:], model.encoder.norm]
    elif args.part == "all":
        trainable = [model]
    model.requires_grad_(False)
    for module in trainable:
        module.requires_grad_(True)
    parameters = [p for p in model.parameters() if p.requires_grad]
    print(f"training {sum(p.numel() for p in parameters):,} parameters ({args.part}) on the CPU")
    optimiser = torch.optim.AdamW(parameters, lr=args.lr, weight_decay=0.01)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimiser, args.steps)

    def forward(rows: list[dict]):
        tensor, sizes = to_tensor([fit(load_rgb(row["image"])) for row in rows])
        return model(torch.from_numpy(tensor), torch.from_numpy(sizes), torch.tensor([row["vertical"] for row in rows]))

    def evaluate() -> float:
        model.eval()
        errors = total = 0
        with torch.inference_mode():
            for row in valid:
                log_probs, lengths = forward([row])
                best = log_probs[:int(lengths[0]), 0].argmax(1).tolist()
                read = "".join(charset[k - 1] for i, k in enumerate(best) if k and (i == 0 or k != best[i - 1]))
                errors += character_errors(read, row["text"])
                total += len("".join(normal(row["text"]).split()))
        return errors / max(1, total)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    def save() -> None:
        save_model(model, str(out / "model.safetensors"))
        for name in ("config.json", "charset.json"):
            shutil.copy2(source / name, out / name)

    best = evaluate()
    print(f"step 0: valid CER {100 * best:.2f}%")
    save()
    for step in range(1, args.steps + 1):
        rows = random.sample(train, min(args.batch, len(train)))
        labels = [[classes[c] for c in row["text"] if c in classes] for row in rows]
        model.eval()  # keep dropout and statistics as shipped; gradients still flow
        log_probs, lengths = forward(rows)
        target = torch.tensor([i for label in labels for i in label], dtype=torch.long)
        loss = torch.nn.functional.ctc_loss(log_probs.float(), target, lengths, torch.tensor([len(l) for l in labels]),
                                            blank=0, zero_infinity=True)
        optimiser.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(parameters, 1.0)
        optimiser.step()
        schedule.step()
        if step % args.eval_every == 0 or step == args.steps:
            score = evaluate()
            better = score < best
            print(f"step {step}: loss {loss.item():.3f}, valid CER {100 * score:.2f}%" + (" (saved)" if better else ""))
            if better:
                best = score
                save()
    print(f"best valid CER {100 * best:.2f}% -> {out}")


def prepare_ppocr(args: argparse.Namespace) -> None:
    out = Path(args.out).resolve()
    (out / "images").mkdir(parents=True, exist_ok=True)
    for split, manifest in (("train", args.train), ("valid", args.valid)):
        labels = []
        for number, row in enumerate(read_manifest(manifest)):
            image = load_rgb(row["image"])
            if row["vertical"]:  # PP-OCR reads left to right: the column is turned on its side, as at inference
                image = np.rot90(image)
            name = f"images/{split}-{number:06d}.png"
            cv2.imwrite(str(out / name), cv2.cvtColor(np.ascontiguousarray(image), cv2.COLOR_RGB2BGR))
            labels.append(f"{name}\t{row['text']}")
        (out / f"{split}.txt").write_text("\n".join(labels) + "\n", encoding="utf-8")
        print(f"wrote {out / f'{split}.txt'} ({len(labels)} lines)")
    print(f"""
In a PaddleOCR checkout, with the PP-OCRv6 medium recognition training weights:

python3 tools/train.py -c configs/rec/PP-OCRv6/PP-OCRv6_medium_rec.yml -o \\
  Global.pretrained_model=<pretrained weights> Global.save_model_dir={out}/model \\
  Train.dataset.data_dir={out} Train.dataset.label_file_list='["{out}/train.txt"]' \\
  Eval.dataset.data_dir={out} Eval.dataset.label_file_list='["{out}/valid.txt"]'

Then export to ONNX and put inference.onnx and inference.yml into models/pp-ocrv6/rec.""")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("reader", choices=["sikadeer", "ppocr"])
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--valid", type=Path, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--model", help="source model folder (default: models.sikadeer in the config)")
    parser.add_argument("--part", choices=["head", "top", "all"], default="head", help="head: the CTC head only")
    parser.add_argument("--steps", type=int, default=500)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--eval-every", type=int, default=50)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if args.steps < 1 or args.batch < 1 or not math.isfinite(args.lr):
        parser.error("steps and batch must be positive")
    try:
        (train_sikadeer if args.reader == "sikadeer" else prepare_ppocr)(args)
    except (ValueError, OSError) as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
