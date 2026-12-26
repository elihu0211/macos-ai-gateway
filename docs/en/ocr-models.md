# Choosing an OCR model

**English** · [繁體中文](../zh-TW/ocr-models.md)

For whoever decides what to put in `model`. How the pipeline works is in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Traditional Chinese), error rates are in [OCR evaluation](ocr-evaluation.md), and calls are in the [API](api.md).

| Model | How it reads | Use it for | Cost |
| :--- | :--- | :--- | :--- |
| `hybrid-ocr` | PP-OCRv6 and SikaDeer-Flash each read every line; disputed lines that are mostly Chinese get a third reading from SikaDeer-OCR | **The default**: print, handwriting, forms, mixed pages | All three models downloaded; lines it cannot settle are marked `⟦a\|b⟧` |
| `pp-ocr` | PP-OCRv6 alone | Large volumes of clean print | One reading, nothing to compare it with; only lines [under a stamp](#writing-under-a-stamp) or [another sheet](#receipts-and-notes-that-overlap) and, in `document.v1`, lines read with low confidence are marked for review |
| `sikadeer-ocr` | The whole image goes to the full SikaDeer-OCR | Field extraction, handwritten notes | Slow; its plain-text mode misses most filled-in values on ruled forms |
| `apple-vision` | Apple Vision (on macOS 26+ also ships the native Swift `RecognizeDocumentsRequest` helper `services/ocr/vision-docs-native` for structured paragraphs, lists, tables, and barcodes) | Print; it needs no downloaded model at run time | Poor on vertical text and handwriting |
| `auto-ocr` | Looks first for a blurry fax or a watermark; otherwise runs `pp-ocr`, then escalates on quality, vertical layout, one weak line or a low median confidence, to `paddleocr-vl` | Pages of mixed difficulty, when the fast path should run first | `text` only; after an escalation the page text is rewritten by the VLM, and a pre-check escalation leaves `lines` empty; if `:8004` is down it falls back to `pp-ocr` |
| `paddleocr-vl` | `mlx-community/PaddleOCR-VL-1.8-bf16` (native Apple Silicon MLX BF16, standalone service `:8004`) | Complex tables, multi-column layouts | Slower autoregressive VLM that generates the page text; cross-check critical numbers with `hybrid-ocr`. One image only, no PDF split |
| `uzhi-ocr` | `Uzhi-AI/Uzhi-OCR-Luma-3.1` (0.85B `qwen3_5`, Apache 2.0, Apple Silicon MLX `:8004`) | Dense tables, formulas, and stamped documents | Generates the page text. Promote it only after a Traditional Chinese `golden.py` run. One image only, no PDF split |

If a document already has a text layer, extract the text instead of running OCR.

## `task`

| `task` | `hybrid-ocr` | `pp-ocr` | `sikadeer-ocr` |
| :--- | :--- | :--- | :--- |
| `text` (default) | The dual-read pipeline | One reader | The full model reads the page |
| `markdown`, `json` | Dual-read lines plus layout and tables | One reader's lines plus layout and tables | The full model reads the page |
| `kv` | The full model reads the page | 400 | The full model reads the page |

`apple-vision` defaults to `text`; on macOS 26+ with `vision-docs-native` compiled, `markdown` and `json` on Chat Completions and `/v1/ocr` route directly to native `RecognizeDocumentsRequest` for paragraphs, lists, tables, and barcodes. The Documents API still accepts only `text` for `apple-vision`. `auto-ocr`, `paddleocr-vl` and `uzhi-ocr` do `text` only (the MLX service's `/v1/ocr` puts the output in `pages[].markdown`).

For `sikadeer-ocr` follow its [publisher's tutorial](https://github.com/OpenFormosa/sikadeer-ocr/blob/main/docs/tutorials/02-read.md) (in Chinese, checked 2026-12): `text` for photos, notes and receipts, `markdown` for printed documents and book pages. A line of text should be at least 30 pixels high, and the long side is reduced to 1280 pixels, so crop a page of small print to the part you need. `/v1/ocr` without `task` means `markdown`: ask for `text` when reading receipts.

PP-DocLayoutV3 finds titles, paragraphs, tables and seals; a table with ruling lines is cut along them, one without goes to SLANet_plus, and every character in a cell comes from a recognised line. A page turned by 90, 180 or 270 degrees is turned upright first (every model except `apple-vision`); an image with only one or two lines is left as it is. A block of text that covers less than a quarter of the page, such as a slip or a card on a large sheet, is judged by itself rather than by the whole page.

## Writing under a stamp

`pp-ocr` and `hybrid-ocr` first take a red stamp off the dark writing it lies over, then look for the lines under it again: dark ink stays dark in the red channel under red. A blue stamp is left on the page: a scan blends it into the writing, the writing takes the stamp's colour, and taking the blue off takes the writing with it. A line under a blue stamp is still for a person to check. Finding one looks for ink that is dark in every channel and is not the stamp's own colour. This goes by colour and shape, with no model; blue also needs a closed outline and blue characters inside it, so that blue pen and a blue ring around black text are not taken for a stamp, and a filled block of blue print is not a stamp either. In [our measurements](ocr-evaluation.md#writing-under-a-red-stamp) of red stamps the fields read correctly went from 3% to 95%; blue stamps have not been measured on that scale.

- **A line under a stamp is always for a person to check** (its `status` is `review`), however sure the reader is: the stamp may hide a stroke.
- When PP-OCRv6 reads a line under a stamp with a confidence below 0.7, the line is read three more times, a little narrower or softer, and the reading that comes up most often is taken. So a 明 written wide apart does not turn into 日明. The [gain](ocr-evaluation.md#writing-under-a-red-stamp) is small, and the line is still for a person to check.
- Every other line stays as it was: a stamp on empty paper, red or blue pen and red or blue print are read from the original image, and boxes keep their coordinates.
- The stamp's own characters stay in `lines` and in the full text, but not in the [field value](api.md#fields-of-a-form) of the same cell.
- `sikadeer-ocr` and `kv` read the original page and skip this step.
- To find out whether a place that should be stamped is empty, use [`stamp_fields`](api.md#missing-stamps).

## Receipts and notes that overlap

`pp-ocr` and `hybrid-ocr` find a sheet that lies on another (by the edges of the paper and the writing cut off there) and sticky notes (near-rectangles of one light colour, almost all of that colour), and look for lines in each part alone, so no line runs from one sheet into another. A printed patch of colour, a photograph, a framed picture, a bar of a chart and a QR code do not count. The edge of the paper is faint; a printed frame does not. The paper beside an edge has to be flat: where wrinkles, the stripes of a photographed screen or the grain of a table leave lines like it all around, none of them counts ([measured](ocr-evaluation.md#image-quality)). There is no model in this, and it always runs.

- Sheet 1 is the lowest and those on it count from 2; lines, blocks and fields of `document.v1` say which one they are on in [`sheet`](document-format.md#sheets-that-overlap). A page with one sheet does not have it.
- **A line partly under another sheet is always for a person to check**: what is underneath cannot be read.
- What is written on a note comes last and never enters a table or a field; Markdown shows it as a quotation.
- Writing hidden under a note or a sheet is not made up.

## Lines that run up the page

Writing in the margin that runs from the bottom up, such as a note printed sideways, is turned upright before every reader sees it. It follows the text of its sheet and enters no field. `bbox` and `polygon` stay in the coordinates of the original image.

## Checks of amounts and dates

With `task` set to `markdown` or `json`, rules check the numbers that were read: quantity × unit price against the amount, the items against the total, an amount in Chinese words against its figures, and the amounts and dates of sheets that overlap (years of the Republic of China are converted).

- **They warn and never change a value.** The lines and fields of a mismatch are for review, and `warnings` names the kind ([codes](document-format.md#warnings-of-the-checks)).
- **Only amounts whose labels mean the same money are compared.** An amount in Chinese words has to be named as the total, by a label on its line, to its left or right above it; a sum insured, a deposit or a fine is not compared. Between two sheets, one of them has to state the amount paid or received: two receipts that each have a total are two purchases.
- A mismatch does not have to be a misreading: the receipt itself can be wrong. No warning does not prove the values right either: nothing is added up when a row has a number that could not be read, or when the amount column also has a discount, postage or a tax.

## Where a language model is involved

| Path | Generates text |
| :--- | :--- |
| `apple-vision`, `pp-ocr` | No |
| `hybrid-ocr`, lines where the readers agree or one clearly wins | No |
| `hybrid-ocr`, disputed lines that are mostly Chinese | Yes, but it only sees that line and only confirms: the mark goes when it reads the same as PP-OCRv6, and its own text never enters the result |
| `hybrid-ocr`, disputed codes and numbers | No, they stay marked for a person |
| `sikadeer-ocr`, `kv` | Yes |
| `paddleocr-vl`, `uzhi-ocr` | Yes, the model generates the page |
| `auto-ocr`, a page that stays on `pp-ocr` | No |
| `auto-ocr`, a page escalated to `paddleocr-vl` | Yes, the model generates the page |

If nothing may be generated, set `full.escalate: false` in `services/ocr/config/ocr_config.yaml`: disputed lines keep their marks for a person. That switch only holds back the third reading of `hybrid-ocr`; `sikadeer-ocr`, `kv`, `paddleocr-vl`, `uzhi-ocr` and an escalated `auto-ocr` page still generate.

## Limitations

| Limitation | What to do |
| :--- | :--- |
| Joined-up or touching handwriting has the highest error rate | Review it; [fine-tune](../../services/ocr/docs/ARCHITECTURE.md#8-微調) on your own data |
| Text the detector misses does not appear | If nothing may be missed, compare with `sikadeer-ocr` |
| Where [lines stand as close as their characters](ocr-evaluation.md#pages-with-their-lines-close-together) and hold only numbers, codes or another language, rows may be read as columns | Review them, or compare with `sikadeer-ocr` |
| The `text` task gives lines and boxes only, no fields | Use `markdown`: tables and "label: value" lines become [fields](api.md#fields-of-a-form). For other layouts use `kv` |
| `kv` can still drop values or misread characters | Review important fields |
| Black or very faint stamps, blue stamps without a closed outline, stamps on a greyscale scan, stamps over pen of the same colour: not taken off, and no reason for a review mark. A blue stamp that is found is left on the page, and the lines under it are still for a person | Scan in colour; review important fields |
| A sheet on top that cuts off no writing, has no visible edge, lies at quite another angle or has crumpled paper along its edges is not taken apart | Scan the sheets one by one, flat |
| Sideways writing that runs down the page, or has only two or three characters, is not turned | Look at the lines marked for review |
| A table with very faint, broken ruling lines cannot be cut along them; the table model estimates the cells and may misplace some. The text and the checks do not depend on it | Scan darker; review important fields |
| Whether a checkbox is ticked is not read; in tables without ruling lines the cells are a model's estimate | Review important fields |
| Apple Vision can write Simplified forms, and any model can write variant forms | For Traditional Chinese use `pp-ocr` or `hybrid-ocr` (no Simplified forms, see [`OCR_LANGUAGES`](configuration.md)); normalise before comparing |
| No Zhuyin | None |
| Chat Completions and a single-image `/v1/ocr` on the OCR service take HEIC (macOS ImageIO); the Documents API, de-identification and MLX OCR do not decode HEIC | Convert to JPEG or PNG first |

No review mark does not mean the text is right. Before it enters a record of consequence, apply your own validation or a human check.
