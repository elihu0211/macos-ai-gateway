# De-identification API

**English** · [繁體中文](../zh-TW/redact-api.md)

The `redact` model takes an image or a PDF and returns it with the personal data painted out, plus a list of what was painted and where. It never lists what the data said. It runs on the same machine as the OCR service and sends nothing anywhere else. For client developers; settings are in [Configuration](configuration.md#redact-service).

It is a set of detectors, not a guarantee. It can miss what has no label or format, and the reading can miss a line. When a page matters, a person looks at the result: [Checking the result](#checking-the-result) says how to make that quick.

## How it works

1. **Read.** The OCR service reads the page with character boxes (`pp-ocr` by default), and with the layout model when seals or pictures are asked for. A PDF is first rendered to one picture per page.
2. **Find.** Rules and checksums find personal data in the text. The layout model and Apple Vision find what is not text.
3. **Erase.** Each box becomes solid black, or, with `fill: "background"`, is made to look like the blank paper around it. Either way it is a new image built from pixels alone: no EXIF, no PNG text chunks, no alpha channel. Nothing of the original page travels with it. A PDF is rebuilt from the painted pictures, so its text layer, form fields, annotations and document information are not in the result: text hidden under a box would otherwise still be there.

## Request

Same shape as OCR: `POST /v1/chat/completions` with exactly one image or PDF as a base64 data URI in `image_url`; a PDF is `data:application/pdf;base64,...` and is recognised by its content. The extra fields go in `extra_body` with the OpenAI SDK.

| Field | Values | Effect |
| :--- | :--- | :--- |
| `model` | `redact` | |
| `entities` | A list from the [table below](#entities); default: all of them; `[]`: none | The kinds of text to find |
| `visual` | A list of `seal`, `image`, `red_seal`, `faces`, `barcodes`; default none | What is not text, to paint as well |
| `ocr_model` | `pp-ocr` (default), `hybrid-ocr`, `apple-vision` | Who reads the page. `apple-vision` has no character boxes, so it paints the whole line; it cannot find seals or pictures. A request with neither `entities` nor `visual` is refused |
| `mask_review` | `true` or `false` (default) | `hybrid-ocr` only: also paint every line it left marked for review, lines under a stamp included |
| `pad` | 0 to 64, default 4 | Pixels added around every box |
| `fill` | `black` (default), `#RRGGBB` or `background` | How a box is erased. `#RRGGBB` paints one colour of your choice, such as `#FFFFFF`; in a colour close to the paper or the text, a reviewer cannot tell where. `background` samples the paper around the box so that the field looks never filled in. See [fill](#fill) |
| `dry_run` | `true` or `false` (default) | Find only: `image` and `pdf` are `null` |
| `dpi` | 72 to 300, default 200 (`REDACT_PDF_DPI`) | PDF only: the resolution its pages are rendered and read at |
| `stream` | Not supported | `true` returns 400 |

PNG, JPEG, TIFF, WebP or BMP. A request may be up to 32 MB, an image or a PDF page up to 50 megapixels, and a PDF up to 20 pages ([settings](configuration.md#redact-service)). A page that is too large is refused, not shrunk. Only inline data URIs; the service never fetches an address. `POST /v1/redact`, called on the service itself, also takes a [multipart upload](document-format.md#how-to-ask-for-it).

### Entities

| Name | Finds | Checked by |
| :--- | :--- | :--- |
| `tw_id` | Taiwan national ID numbers, such as `A123456789` | The check digit |
| `phone` | Mobile (`0912-345-678`, `+886 912 345 678`), landline (`02-2345-6789`, `(02) 2345 6789`) and toll-free (`0800-123-456`) numbers | libphonenumber, and the shape of a number |
| `email` | E-mail addresses | The format |
| `card` | Card numbers of 13 to 19 digits | Luhn |
| `arc` | Resident certificate numbers: the new kind (`A800000014`) by its check digit, the old kind (two letters and eight digits) after a label such as 居留證號 | The check digit, or the label |
| `passport` | The 6 to 12 letters and digits after a label such as 護照號碼 | The label |
| `health_card` | The 12 digits after a label such as 健保卡號 | The label |
| `account` | The digits after a label such as 銀行帳號, 匯款帳號 or 帳號 | The label |
| `name` | The 2 to 4 characters after a label such as 姓名, 收件人, 收貨人, 聯絡人 or 申請人; and, without a label, the names Apple's on-device model finds | The label, or the model |
| `address` | A Taiwan street address: the road (路, 街 or 大道), the number ending in 號, and what is written around them, from the county or city down to the floor and room | The form: a road, then a number and 號 |

**Rules.** What each kind looks for is in [`rules.toml`](../../services/redact/src/redaction/rules.toml), not in the code. To add a kind, a label, a name of a field or a check, write the same kind of file and set `REDACT_RULES_FILE` to it ([configuration](configuration.md#redact-service)); a new kind appears in `entities` as soon as the service starts. It cannot replace or remove a built-in rule, and a rule that cannot be used stops the service at start instead of being skipped.

Full-width digits and letters match too. The label of a labelled value stays readable: only the value is painted. An address is painted whole, county or city and district included, and a label right before it may be taken with it when there is no punctuation between them. A district alone, or a road with no number, is not an address and stays.

**Forms.** A form often keeps a label in one cell and its value in the next, which the reading has as two lines. A line that is only a label, such as `姓名：`, takes the value in the cell to its right on the same row. In a row of headings, such as 姓名 電話 地址, it takes the value under the heading. A heading is never taken for a value, and a label with an empty cell beside it takes nothing: the next field is not its value.

**Names without a label.** When `name` is asked for, the text of each page also goes to Apple's on-device model (Foundation Models, macOS 26 with Apple Intelligence on), through a helper `scripts/setup.sh` compiles. It runs on this Mac, never on Private Cloud Compute, and adds about half a second to a page. Every place a found name stands on a line is painted; a name broken over two lines is missed. The answer says in `name_model` whether the model looked. Where it did not (no model, a refusal, `REDACT_NAME_MODEL=false`) the request still succeeds with the rules alone, so check that field. The text of a page is written by whoever made it and could try to talk the model out of answering: the rules do not depend on it. An update of macOS may change the model; measure again with `services/redact/evaluate_names.py`.

**Left alone on purpose.** The company number (統一編號, 統編) is public business information, not personal data, so it stays, with company names, amounts, dates and the body of a contract.

### Visual

| Name | Paints | Found by |
| :--- | :--- | :--- |
| `seal` | Seal and stamp regions | The layout model (`pp-ocr`, `hybrid-ocr`) |
| `image` | Every picture region, a logo and a photo alike | The layout model |
| `red_seal` | Patches of red ink about the size of a stamp, whatever the layout model made of them | Colour alone, with OpenCV, on this machine; needs no model, so it also works with `apple-vision` |
| `faces` | Faces, with a margin of a fifth of their size | Apple Vision, on this machine |
| `barcodes` | Barcodes and QR codes; the payload is never read | Apple Vision, on this machine |

One object can be found twice, as an `image` and as a `barcodes`: it is painted once and counted under both. There is no handwritten-signature detector. A seal that the layout model does not recognise, such as a plain square one, is caught by `red_seal` when it is red. `red_seal` cannot tell a stamp from a red logo or a block of red text of the same size, so it paints those too, and it does not see a blue or a black stamp.

### Fill

| Value | The box becomes | Use it when |
| :--- | :--- | :--- |
| `black` | Solid black | A person will look at the page: black shows where something was taken out. Google DLP's default is black too |
| `#RRGGBB` | One colour of your choice | To match a document's style, or to tell purposes apart by colour |
| `background` | The paper around it | The page goes to OCR or another reader next, and a black box would be taken for a table cell or a stain |

`background` samples a margin of 8 pixels around each box, leaving out every box being erased and every stroke of ink in the margin, such as the line of a table, so that nothing that is being erased and nothing next to it is carried in. Flat paper is filled with its own colour. Patterned or shaded paper is filled by Telea inpainting, which carries the pattern across the box. A box of more than 200,000 pixels is filled flat. It takes about a tenth of a second for a page.

The pixels under a box are replaced either way, and none of them is used to make the new ones. With `background` nothing on the page shows where something was removed, so keep `findings` if someone has to check.

The lines of a table are left alone. They are found on the page as long, thin, straight strokes (red ink is left out, so a seal's frame is not one), down to 30 levels of brightness off the paper; a fainter line is taken for paper. The margin that `pad` adds to a box of text stops at such a line, so it is never painted over the line or over the cell on its other side, and `pad` does not have to be kept small for a value that sits close to a line. Where a box of text crosses a line that goes on beyond it at both ends, the line is kept. A line that begins and ends inside the box, such as one struck through a value, is erased with it. A seal, a picture, a face or a barcode is erased whole, lines inside it included. A stroke of a character that touches a line leaves, at most, a piece of it about as thick as the line.

With `background` the faint ripple that JPEG compression leaves up to 4 pixels beyond a box is made paper too, so that no shadow of the characters stays. It is taken out only where it can be told from the paper's own grain (more than 3 standard deviations off) and where it is reached from the box without crossing ink: a neighbour's edge and a table line are not touched.

A box that ends a little short of a stroke is widened at its ends, up to 10 pixels, to take the stroke in; it does not follow a table line along the box, and it stops at a ruled line.

## Response

A standard `chat.completion`. `choices[0].message.content` is a JSON string:

```json
{
  "image": "data:image/png;base64,iVBORw0KGgo...",
  "findings": [
    {"type": "name", "source": "text", "box": [155, 78, 290, 129]},
    {"type": "tw_id", "source": "text", "box": [273, 139, 517, 189]},
    {"type": "barcodes", "source": "vision", "box": [700, 429, 887, 618]}
  ],
  "counts": {"name": 1, "tw_id": 1, "barcodes": 1},
  "width": 1000, "height": 640,
  "ocr_model": "pp-ocr", "review": 0, "truncated": false, "name_model": true,
  "fill": "black", "dry_run": false, "seconds": 1.762
}
```

| Field | Meaning |
| :--- | :--- |
| `image` | For an image: the redacted page, always a PNG of the same size as the upright input. `null` for a PDF and for `dry_run` |
| `pdf` | For a PDF: the redacted document, one picture per page, each as large on paper as the original page. `null` for an image and for `dry_run` |
| `findings[].type` | An entity, a visual name, or `review`: a line painted by `mask_review` that held no data of a known kind |
| `findings[].source` | `text`, `layout`, `color`, `vision` or `review` |
| `findings[].page` | PDF only: the page, counted from 1 |
| `findings[].box` | `[x0, y0, x1, y1]` in pixels from the top left, as painted, padding included. EXIF orientation is applied first, so a photo taken sideways is measured upright. For a PDF, pixels of the page as rendered at `dpi`: multiply by 72 ÷ `dpi` for points |
| `counts` | The number of findings of each type |
| `width`, `height` | The size of the image; `null` for a PDF |
| `pages` | PDF only, otherwise `null`: for each page its `page` number, `width` and `height` in pixels at `dpi`, `review` and `truncated` |
| `dpi` | PDF only: the resolution the pages were rendered at |
| `fill` | The fill that was used: `black`, `#RRGGBB` or `background` |
| `review` | Lines `hybrid-ocr` left marked for review and, with either engine, lines [under a stamp](ocr-models.md#writing-under-a-stamp): they may be misread exactly where the data is. For a PDF, the total |
| `truncated` | The reading ran too long, so lines may be missing. For a PDF, true when any page did |
| `name_model` | `true`: the model looked for names in all of the text. `false`: it did not, so only labelled names were found. `null`: names were not asked for. For a PDF, `false` when any page was not looked at, and each of `pages` has its own. `/v1/redact` reports it as the warning `names_unchecked` |

For a PDF the same keys come back with `image` `null`, `pdf` set and the extras above:

```json
{
  "image": null,
  "pdf": "data:application/pdf;base64,JVBERi0xLjQK...",
  "findings": [{"page": 1, "type": "tw_id", "source": "text", "box": [187, 160, 326, 190]}],
  "counts": {"tw_id": 1},
  "width": null, "height": null,
  "pages": [{"page": 1, "width": 1654, "height": 2339, "review": 0, "truncated": false, "name_model": true}],
  "dpi": 200,
  "ocr_model": "pp-ocr", "review": 0, "truncated": false, "name_model": true,
  "fill": "black", "dry_run": false, "seconds": 2.0
}
```

`usage` counts are always 0.

## Checking the result

A clean answer is not proof that the page is clean. Before you trust a page:

- `truncated: true`, or `review` above 0 without `mask_review`: have a person look.
- `name_model: false`: names without a label were not looked for.
- Send the redacted image back with `dry_run: true`. It should find nothing. It uses the same detectors, so it catches a box that missed a character, not a kind of data the detectors do not know.
- `findings` tell a reviewer where to look, and carry no values.

## Errors

The OpenAI error shape; branch on the status.

| Status | Meaning | What to do |
| :--- | :--- | :--- |
| 400 | Bad request: unknown `entities`, `visual` or `fill` name, seals with `apple-vision`, no image or two, an undecodable image, a PDF that is damaged or needs a password | Fix it; do not retry |
| 413 | Request, image or PDF page over the limit, or a PDF with too many pages | Send less: split the document |
| 422 | A field of the wrong type | Fix it |
| 429 | Queue full or waited in it too long, or no memory left for the request body | Back off and retry |
| 502 | The OCR service gave no usable reading, or one that does not belong to this image | Retry; tell the operator if it persists |
| 503 | The OCR service or Apple Vision could not do its part, or a worker was replaced | Retry later |

The service fails closed: when a detector cannot run it answers with an error and no image, never an image with less painted than was asked.

## Examples

### Python

```python
import base64
import json
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="sk-...", timeout=900)
with open("scan.png", "rb") as file:
    page = "data:image/png;base64," + base64.b64encode(file.read()).decode()

reply = client.chat.completions.create(
    model="redact",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}],
    extra_body={"entities": ["tw_id", "phone", "email"], "visual": ["seal", "barcodes"]},
)
result = json.loads(reply.choices[0].message.content)
with open("scan.redacted.png", "wb") as file:
    file.write(base64.b64decode(result["image"].partition(",")[2]))
print(result["counts"])
```

### Command line

Standard library only, so it also runs with the Python that ships with macOS:

```bash
export OCR_API_KEY=sk-...
python3 services/redact/examples/redact.py scan.png scan.redacted.png --visual seal,faces,barcodes
python3 services/redact/examples/redact.py contract.pdf contract.redacted.pdf
python3 services/redact/examples/redact.py scan.png --dry-run
```

## What it does not do

- **Not every name, and not every address.** Names without a label rest on a model and can be missed, above all nicknames; without the model they are not found at all (`name_model`). An address with no road and number, such as one that names only a village, is not found either.
- **Long documents, and a PDF that stays text.** A PDF is read in the request, up to 20 pages, and comes back as pictures: there is no selectable text. Longer documents would need the asynchronous [Documents API](documents-api.md), which does not de-identify yet.
- **No blur or mosaic.** They can often be partly reversed. Both fills, black and background, destroy the pixels they cover.
- **No allow list, deny list or custom pattern yet.** The kinds above are the whole set.
- **No signature detector.** One that is licensed for this project (Apache 2.0, not AGPL) has still to be chosen and evaluated.

## Privacy

The service logs no page and no finding; the gateway keeps usage and status only (`store_prompts_in_spend_logs: false`). The OCR service is reached on `127.0.0.1`. Faces and barcodes are found by Apple Vision in this process, not by a remote service.
