# Choosing an OCR model

**English** · [繁體中文](../zh-TW/ocr-models.md)

For deciding what to put in `model`, and for the reasoning behind it. Error rates are in [Evaluation](ocr-evaluation.md); how to call is in the [API reference](api.md).

| Model | How it works | Good for | Cost |
| :--- | :--- | :--- | :--- |
| `apple-vision` | Vision returns the text lines | Printed pages, screenshots, clean documents | Nothing to download; often misreads handwriting |
| `sikadeer-ocr` | The whole image goes to SikaDeer-OCR | Handwritten notes, single lines, vertical text, widely spaced characters | About 2.5 GB of weights, 8 GB of memory or more; long edge resized to 1280 px |
| `hybrid-ocr` | Vision finds line boxes, SikaDeer-OCR re-reads each at full resolution | Filled forms, dense pages, mixed handwriting and print | Needs the SikaDeer weights too; text Vision did not box is missing |

If a page already has a text layer, extract the text directly instead of running OCR.

## Traditional Chinese handwriting: choose by layout

No model is best on every layout.

| Image | Use | What goes wrong otherwise |
| :--- | :--- | :--- |
| Handwriting only: notes, single lines, vertical text | `sikadeer-ocr` | `hybrid-ocr` is usually as good, but splits widely spaced photos into single characters and misreads them |
| Forms, mixed print and handwriting | `hybrid-ocr` | `sikadeer-ocr` reading the whole image drops fields and inserts text that is not there |
| Dense pages, long edge over 1280 px | `hybrid-ocr` | `sikadeer-ocr` misreads characters and digits after downscaling, without marking it |

## How the hybrid mode decides

`hybrid-ocr` takes only the line boxes from Vision; all text is re-read by SikaDeer-OCR. There is no shortcut that keeps Vision's text when its confidence is high. Vision reports only 0.3, 0.5 or 1.0: a perfectly read printed line is often 0.5, a line with missing characters can score 1.0, and a handwritten line with a wrong first character scores the same as a correct one (checked 2026-12). No threshold separates right from wrong.

Vision often cuts one handwritten line into several boxes, and reading each box alone shows the model fragments. So boxes that sit side by side on a row, closer than 0.6 of the line height, are merged first. Vertical columns are not merged and are ordered right to left.

For the `text` task `sikadeer-ocr` runs only the main decoder, not the library's `text` mode: that mode adds a per-line recheck on white backgrounds which splits widely spaced handwriting into single characters and returns unrelated text. The cost is that whole-image results carry no disagreement marks.

## Limitations

| Limitation | What to do |
| :--- | :--- |
| Text Vision did not box is missing from `hybrid-ocr` results | If omissions are unacceptable, also run `sikadeer-ocr` and compare |
| Output is lines of text, not fields | Map fields yourself using `lines[].bbox` |
| The `text` task of `sikadeer-ocr` drops most handwritten values on ruled forms | Use `hybrid-ocr` for forms; with `sikadeer-ocr` alone set `task` to `json`, `markdown` or `kv` |
| `json`, `markdown` and `kv` can still drop or misread values | Review important fields by hand |
| Stamps, checkboxes and table structure are not handled | Use a separate layout analysis |
| Apple Vision may return Simplified or variant forms even with `zh-Hant` | Normalize character forms before comparing |
| SikaDeer-OCR often outputs full-width punctuation as half-width | Apply NFKC normalization before comparing |
| SikaDeer-OCR does not support Zhuyin, and vertical printed documents have many errors | Review by a person |
| HEIC is not supported | Convert first: `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |

An unmarked result is not necessarily correct. Before writing into an official record, validate with your own rules or a human review.
