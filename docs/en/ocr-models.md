# Choosing an OCR model

**English** · [繁體中文](../zh-TW/ocr-models.md)

For whoever decides what to put in `model`. How the pipeline works is in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Traditional Chinese), error rates are in [OCR evaluation](ocr-evaluation.md), and calls are in the [API](api.md).

| Model | How it reads | Use it for | Cost |
| :--- | :--- | :--- | :--- |
| `hybrid-ocr` | PP-OCRv6 and SikaDeer-Flash each read every line; disputed lines that are mostly Chinese get a third reading from SikaDeer-OCR | **The default**: print, handwriting, forms, mixed pages | All three models downloaded; lines it cannot settle are marked `⟦a\|b⟧` |
| `pp-ocr` | PP-OCRv6 alone | Large volumes of clean print | One reading, nothing to compare it with; only lines [under a red stamp](#writing-under-a-red-stamp) and, in `document.v1`, lines read with low confidence are marked for review |
| `sikadeer-ocr` | The whole image goes to the full SikaDeer-OCR | Field extraction, handwritten notes | Slow; its plain-text mode misses most filled-in values on ruled forms |
| `apple-vision` | Apple Vision | Print, when you do not want to download any model | Poor on vertical text and handwriting |

If a document already has a text layer, extract the text instead of running OCR.

## `task`

| `task` | `hybrid-ocr` | `pp-ocr` | `sikadeer-ocr` |
| :--- | :--- | :--- | :--- |
| `text` (default) | The dual-read pipeline | One reader | The full model reads the page |
| `markdown`, `json` | Dual-read lines plus layout and tables | One reader's lines plus layout and tables | The full model reads the page |
| `kv` | The full model reads the page | 400 | The full model reads the page |

`apple-vision` does `text` only.

For `sikadeer-ocr` follow its [publisher's tutorial](https://github.com/OpenFormosa/sikadeer-ocr/blob/main/docs/tutorials/02-read.md) (in Chinese, checked 2026-12): `text` for photos, notes and receipts, `markdown` for printed documents and book pages. A line of text should be at least 30 pixels high, and the long side is reduced to 1280 pixels, so crop a page of small print to the part you need. `/v1/ocr` without `task` means `markdown`: ask for `text` when reading receipts.

PP-DocLayoutV3 finds titles, paragraphs, tables and seals; a table with ruling lines is cut along them, one without goes to SLANet_plus, and every character in a cell comes from a recognised line. A page turned by 90, 180 or 270 degrees is turned upright first (every model except `apple-vision`); an image with only one or two lines is left as it is.

## Writing under a red stamp

`pp-ocr` and `hybrid-ocr` first take a red stamp off the dark writing it lies over, then look for the lines under it again: dark ink stays dark in the red channel. This goes by colour and shape, with no model. In [our measurements](ocr-evaluation.md#writing-under-a-red-stamp) the fields read correctly went from 3% to 95%.

- **A line under a stamp is always for a person to check** (its `status` is `review`), however sure the reader is: the stamp may hide a stroke.
- When PP-OCRv6 reads a line under a stamp with a confidence below 0.7, the line is read three more times, a little narrower or softer, and the reading that comes up most often is taken. So a 明 written wide apart does not turn into 日明. The [gain](ocr-evaluation.md#writing-under-a-red-stamp) is small, and the line is still for a person to check.
- Every other line stays as it was: a stamp on empty paper, red pen and red print are read from the original image, and boxes keep their coordinates.
- The stamp's own characters stay in `lines` and in the full text, but not in the [field value](api.md#fields-of-a-form) of the same cell.
- `sikadeer-ocr` and `kv` read the original page and skip this step.
- To find out whether a place that should be stamped is empty, use [`stamp_fields`](api.md#missing-stamps).

## Where a language model is involved

| Path | Generates text |
| :--- | :--- |
| `apple-vision`, `pp-ocr` | No |
| `hybrid-ocr`, lines where the readers agree or one clearly wins | No |
| `hybrid-ocr`, disputed lines that are mostly Chinese | Yes, but it only sees that line and only confirms: the mark goes when it reads the same as PP-OCRv6, and its own text never enters the result |
| `hybrid-ocr`, disputed codes and numbers | No, they stay marked for a person |
| `sikadeer-ocr`, `kv` | Yes |

If nothing may be generated, set `full.escalate: false` in `services/ocr/config/ocr_config.yaml`: disputed lines keep their marks for a person.

## Limitations

| Limitation | What to do |
| :--- | :--- |
| Joined-up or touching handwriting has the highest error rate | Review it; [fine-tune](../../services/ocr/docs/ARCHITECTURE.md#8-微調) on your own data |
| Text the detector misses does not appear | If nothing may be missed, compare with `sikadeer-ocr` |
| Where [lines stand as close as their characters](ocr-evaluation.md#pages-with-their-lines-close-together) and hold only numbers, codes or another language, rows may be read as columns | Review them, or compare with `sikadeer-ocr` |
| The `text` task gives lines and boxes only, no fields | Use `markdown`: tables and "label: value" lines become [fields](api.md#fields-of-a-form). For other layouts use `kv` |
| `kv` can still drop values or misread characters | Review important fields |
| Blue, black or very faint stamps, stamps on a greyscale scan, stamps over red pen: not taken off, and no reason for a review mark | Scan in colour; review important fields |
| Whether a checkbox is ticked is not read; in tables without ruling lines the cells are a model's estimate | Review important fields |
| Apple Vision can write Simplified forms, and any model can write variant forms | For Traditional Chinese use `pp-ocr` or `hybrid-ocr` (no Simplified forms, see [`OCR_LANGUAGES`](configuration.md)); normalise before comparing |
| No Zhuyin, no HEIC | Convert HEIC first: `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |

No review mark does not mean the text is right. Before it enters a record of consequence, apply your own validation or a human check.
