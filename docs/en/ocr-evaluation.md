# OCR evaluation

**English** · [繁體中文](../zh-TW/ocr-evaluation.md)

Character error rate (CER, lower is better) of each model by layout. Measured on an M4 Pro, checked 2026-12. The architectures that were compared are in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md#1-選定的架構與依據) (Traditional Chinese).

## Handwriting

| Images (count) | `apple-vision` | `pp-ocr` | `sikadeer-ocr` (`text`) | `hybrid-ocr` |
| :--- | ---: | ---: | ---: | ---: |
| Handwritten lines (20) | 12.8% | 4.9% | **1.9%** | 3.4% |
| Handwritten vertical (8) | 100% | 4.7% | **0.0%** | **0.0%** |
| Touching characters (16) | 57.7% | 27.9% | **24.0%** | 28.9% |
| Low resolution (16) | 14.6% | 7.5% | **0.9%** | 1.9% |
| Handwritten pages (6) | 12.8% | 5.9% | 2.5% | **1.6%** |
| Handwritten forms (8) | 10.2% | 6.2% | 18.0% | **1.6%** |
| All (74) | 21.5% | 8.2% | 8.7% | **4.6%** |

The full model reads single lines best and drops filled-in values on forms; `hybrid-ocr` covers both and is lowest overall. On single lines, single columns and low resolution `sikadeer-ocr` still beats `hybrid-ocr`.

`hybrid-ocr` left 33 of 60 small handwriting images (lines, vertical, touching, low resolution) without any review mark, and 6 of those still held a wrong character. **No mark does not mean right.**

## Print

| Images (count) | `pp-ocr` | `hybrid-ocr` |
| :--- | ---: | ---: |
| Synthetic documents, scan (14) | **0.11%** | 0.16% |
| Synthetic documents, blurred (14) | **0.43%** | 0.82% |
| Public government review guideline, clean (24) | 2.26% | **2.20%** |
| Public government review guideline, scan (24) | 1.70% | **1.69%** |
| Public government review guideline, blurred (24) | 3.50% | **3.11%** |

For volumes of print `pp-ocr` is enough; what `hybrid-ocr` adds is handwriting and review marks.

## The third reading is for Chinese lines only

Not every disputed line goes to the full model: only lines that are mostly Chinese, and a third reading that writes a number neither CTC reader saw is ignored. On codes and numbers the generative model turns `0` into `O` and drops digits. The table counts lines without a review mark that do not match the truth.

| Images | All disputed lines sent | Current rule |
| :--- | ---: | ---: |
| Synthetic documents, blurred | 10 | 3 |
| Guideline, clean | 135 | 110 |
| Guideline, scan | 123 | 89 |
| Guideline, blurred | 83 | 75 |

The six handwriting groups have the same error rates under both rules.

## Tables and page direction (`markdown`)

Eight synthetic pages of a waste disposal plan with 16 ruled tables and 370 cells, each clean, scanned and blurred. "In place" means the cell's text appears in the right row and column.

| Approach | Measure | Clean | Scan | Blurred |
| :--- | :--- | ---: | ---: | ---: |
| Layout + cells cut along rulings (shipped) | In place | **100%** | **100%** | **95.4%** |
| Layout + SLANet_plus only | In place | 100% | 100% | 91.4% |
| Layout + cells cut along rulings (shipped) | Text read | **100%** | **100%** | **96.8%** |
| Full SikaDeer-OCR reading the page | Text read | 94.1% | 95.7% | 50.5% |

The full model's Markdown has no table structure, so it has no "in place" figure. Most errors left on blurred pages are misread characters. On the eight handwritten forms, cells in place were 65.6% with `pp-ocr` and 74.2% with `hybrid-ocr`.

With the same printed content and the rulings removed, the layout model finds only about half of the tables and 23% to 38% of cells land in place; the text is still kept (97% to 100%), as paragraphs. **Do not treat a table without ruling lines as structured data.**

Page direction: on another six synthetic documents turned by 90, 180 and 270 degrees, character error rate with `pp-ocr` was about 90% at 90 and 180 degrees and 3.1% at 270 without correction, and 0.15% at all three with it. The full model reads next to nothing from a turned page (0 to 1 of 38 cells found) and 29 once it is upright.

## Method

The 74 handwriting images are composed from a public [Traditional Chinese handwritten character set](https://github.com/AI-FREE-Team/Traditional-Chinese-Handwriting-Dataset) (CC BY-NC-SA 4.0, not included here) into lines, columns, forms and pages with known text. Photos are simulated with tilt, uneven light, blur, noise and JPEG compression. "Touching characters" overlap each other, the closest thing to joined-up writing in the set. The printed pages are synthetic documents and pages of a public government publication rendered to images, degraded the same way.

## What these numbers do not say

**They are not the accuracy on your documents**: composed characters have no joined strokes, synthetic layouts and sentences are simple, and the arbitration thresholds and the third-reading rule were chosen on images of this kind. Measure your own samples before relying on the output:

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

`labels.jsonl` has one image per line: `{"image": "page.png", "text": "the full ground truth"}`.
