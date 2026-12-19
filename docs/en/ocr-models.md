# Choosing an OCR model

**English** · [繁體中文](../zh-TW/ocr-models.md)

For whoever decides what to put in `model`. How the pipeline works is in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Traditional Chinese), error rates are in [OCR evaluation](ocr-evaluation.md), and calls are in the [API](api.md).

| Model | How it reads | Use it for | Cost |
| :--- | :--- | :--- | :--- |
| `hybrid-ocr` | PP-OCRv6 and SikaDeer-Flash each read every line; disputed lines get a third reading from SikaDeer-OCR | **The default**: print, handwriting, forms, mixed pages | All three models downloaded; lines it cannot settle are marked `⟦a\|b⟧` |
| `pp-ocr` | PP-OCRv6 alone | Large volumes of clean print | No review marks |
| `sikadeer-ocr` | The whole image goes to the full SikaDeer-OCR | Field extraction, Markdown or JSON, handwritten notes | Slow; its plain-text mode misses most filled-in values on ruled forms |
| `apple-vision` | Apple Vision | Print, when you do not want to download any model | Poor on vertical text and handwriting |

If a document already has a text layer, extract the text instead of running OCR.

## `task`

| `task` | `hybrid-ocr` | `sikadeer-ocr` | Others |
| :--- | :--- | :--- | :--- |
| `text` (default) | The dual-read pipeline | Reads the whole page | Available |
| `markdown`, `json`, `kv` | Passed to the full model for the whole page | The same | 400 |

## Where a language model is involved

| Path | Generates text |
| :--- | :--- |
| `apple-vision`, `pp-ocr` | No |
| `hybrid-ocr`, lines where the readers agree or one clearly wins | No |
| `hybrid-ocr`, disputed lines | Yes, but it only sees that line, and stays marked unless it agrees with a CTC reading |
| `sikadeer-ocr`, `markdown` / `json` / `kv` | Yes |

If nothing may be generated, set `full.escalate: false` in `services/ocr/config/ocr_config.yaml`: disputed lines keep their marks for a person.

## Limitations

| Limitation | What to do |
| :--- | :--- |
| Joined-up or touching handwriting has the highest error rate | Review it; [fine-tune](../../services/ocr/docs/ARCHITECTURE.md#8-微調) on your own data |
| Text the detector misses does not appear | If nothing may be missed, compare with `sikadeer-ocr` |
| Lines and boxes only: the `text` task maps no fields | Use `kv`, or map `lines[].bbox` yourself |
| `json`, `markdown` and `kv` can still drop values or misread characters | Review important fields |
| Stamps, checkboxes and table structure are not handled | Do layout analysis separately |
| Apple Vision can write Simplified forms, and any model can write variant forms | For Traditional Chinese use `pp-ocr` or `hybrid-ocr` (no Simplified forms, see [`OCR_LANGUAGES`](configuration.md)); normalise before comparing |
| No Zhuyin, no HEIC | Convert HEIC first: `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |

No review mark does not mean the text is right. Before it enters a record of consequence, apply your own validation or a human check.
