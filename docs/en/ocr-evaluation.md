# OCR evaluation

**English** · [繁體中文](../zh-TW/ocr-evaluation.md)

Character error rate (CER, lower is better) of the three models on different layouts; in brackets, images read without a single error. Checked 2026-12. How models are chosen is in [Choosing a model](ocr-models.md).

| Images | `apple-vision` | `sikadeer-ocr` | `hybrid-ocr` |
| :--- | :--- | :--- | :--- |
| Handwritten lines and short notes | 8.3% (69/126) | **0.0% (126/126)** | **0.0% (126/126)** |
| Handwritten vertical, two columns | 43.7% (1/8) | **0.0% (8/8)** | **0.0% (8/8)** |
| Very widely spaced, photographed | 24.6% (4/20) | **0.0% (20/20)** | 15.7% (8/20) |
| Dense handwritten page | 8.0% (0/4) | 1.8% (2/4) | **0.2% (2/4)** |
| Handwritten filled form | 5.6% (0/12) | 15.7% (0/12) | **0.0% (12/12)** |
| Dense printed A4 | 0.6% (0/1) | 17.1% (0/1) | **0.0% (1/1)** |

## Method

The test images were assembled from the public [Traditional Chinese handwriting character set](https://github.com/AI-FREE-Team/Traditional-Chinese-Handwriting-Dataset) (CC BY-NC-SA 4.0, not included here) into lines, columns, forms and pages with known answers. "Photographed" means simulated tilt, uneven light, blur, noise and JPEG compression.

## Limits of these numbers

**They do not represent your documents.** Assembled characters have no cursive strokes, layouts and wording are synthetic, and the routing rules and code fixes were tuned on the same kind of samples. Vertical text was only tested as short handwritten columns. Test with your own samples before using it on real data.
