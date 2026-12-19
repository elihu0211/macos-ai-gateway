# OCR evaluation

**English** · [繁體中文](../zh-TW/ocr-evaluation.md)

Character error rate (CER, lower is better) of each model by layout. Measured on an M4 Pro, checked 2026-12. The architectures that were compared are in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md#1-選定的架構與依據) (Traditional Chinese). `pp-ocr` and `hybrid-ocr` were measured before PP-OCRv6 stopped writing Simplified forms.

| Images (count) | `apple-vision` | `pp-ocr` | `sikadeer-ocr` (`text`) | `hybrid-ocr` |
| :--- | ---: | ---: | ---: | ---: |
| Handwritten lines (30) | 12.3% | 1.4% | **0.0%** | **0.0%** |
| Handwritten vertical (8) | 100% | 1.0% | **0.0%** | **0.0%** |
| Chinese typefaces (24) | 0.6% | **0.0%** | 0.6% | 0.3% |
| Printed pages (4) | 0.4% | **0.0%** | 0.9% | 0.9% |
| Touching characters (16) | 61.4% | 31.5% | **25.4%** | 27.4% |
| Low resolution (16) | 14.9% | 4.6% | **0.0%** | 0.5% |
| Print and handwriting (3) | 6.2% | 1.1% | 1.1% | **0.4%** |
| Form field values (36) | 30 | 33 | 7 | **36** |
| Stamped form field values (36) | 23 | 27 | 2 | **30** |

The two form rows count the values found, so higher is better.

## Method

113 images. Handwriting is composed from a public [Traditional Chinese handwritten character set](https://github.com/AI-FREE-Team/Traditional-Chinese-Handwriting-Dataset) (CC BY-NC-SA 4.0, not included here) into lines, columns, forms and pages with known text. Photos are simulated with tilt, uneven light, blur, noise and JPEG compression. "Touching characters" overlap each other, the closest thing to joined-up writing in the set.

## What these numbers do not say

**They are not the accuracy on your documents**: composed characters have no joined strokes, layouts and sentences are synthetic, and the arbitration thresholds were chosen on the same images. Measure your own samples before relying on the output:

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

`labels.jsonl` has one image per line: `{"image": "page.png", "text": "the full ground truth"}`.
