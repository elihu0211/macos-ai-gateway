# De-identification specification

**English** · [繁體中文](../zh-TW/redact-spec.md)

For people who maintain or evaluate the `redact` model: its scope, what it is required to do, how it is built, how it compares with mainstream designs and how it is checked. Request fields are in the [De-identification API](redact-api.md), settings in [Configuration](configuration.md#redact-service), and how the whole gateway fits together in [Architecture](architecture.md).

## Scope

"De-identification" here means **erasing chosen content from an image or a PDF**. It is one means of de-identifying; it does not guarantee that the result is de-identified in law.

- [Article 17 of the Enforcement Rules of Taiwan's Personal Data Protection Act](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=I0050022) treats data as not identifying a person when codes, anonymisation, hiding part of the data or other means leave no way to identify them. Erasing is "hiding part of the data", but whether that is enough depends on whether **what remains** can identify the person.
- Under the [Act](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=I0050021), personal data includes whatever identifies a person directly or indirectly. Content that no detector looks for, context and layout can all be indirect clues.
- [NIST SP 800-188](https://csrc.nist.gov/pubs/sp/800/188/final) defines de-identification as removing the association between the data and the person, and notes that tools which only mask may not be enough.

So whether a result needs human review, and whether it may be used as de-identified data, depends on the use; ask legal counsel where it matters.

Not done: tokenisation, pseudonymisation or date shifting of text and tables (Google's [`content:deidentify`](https://docs.cloud.google.com/sensitive-data-protection/docs/reference/rest/v2/projects.content/deidentify) does that); reversible masking; video.

## Requirements

| # | Requirement | How it is met | How it is checked |
| :--- | :--- | :--- | :--- |
| R1 | What is found is gone from the pixels | Each box is erased in a new image: solid black, or the colour and pattern of the paper around it (`fill`) | The result sent back with `dry_run` finds nothing |
| R2 | Nothing else of the original travels with the result | The image is built from pixels alone; a PDF is rebuilt from page pictures | No EXIF, text chunks or alpha; a PDF has no text layer, form fields, annotations or author, and a search of its bytes finds none of the data |
| R3 | The answer and the logs never hold the data | `findings` carry a type and a box; error text never quotes a page | Tests that plant a secret in a reading and look for it in answers and tracebacks; a search of the logs after live runs |
| R4 | It fails closed | A detector that cannot run gives an error and no image | OCR service down gives 503 and no output file |
| R5 | Nothing leaves the machine | Every part runs here; the one address it calls is the OCR service, on loopback unless `REDACT_OCR_URL` says otherwise | The code calls nothing else |
| R6 | It is bounded | Limits on body, pages, megapixels, queue and job time | The refusals are tested here; the queue and the replacement of a hung worker are tested with the shared queueing module |
| R7 | It looks like the rest of the gateway | OpenAI-compatible chat completions, routed by LiteLLM | A request through the gateway, in CI's install job, which runs on `main`, weekly and on demand, not on a pull request |
| R8 | A new kind of data can be found without changing code | Rules in the file `REDACT_RULES_FILE` names are added after the built-in ones and cannot replace or remove them; a rule that cannot work stops the service at start | The rules-file unit tests |

It is a set of detectors, not a guarantee: R1 holds for what the detectors find, and the [API reference](redact-api.md#what-it-does-not-do) lists what they cannot find.

## Threat model

Assume whoever holds a result wants the erased content back, or wants to identify the person from the file.

| Attack | Answer | What is left |
| :--- | :--- | :--- |
| Read the text layer, form fields or annotations under a black box | The result is built from pixels alone | Closed |
| Read EXIF, author and other metadata | The same | Closed |
| Reverse a blur or a mosaic | Neither is used; the pixels are replaced | Closed |
| Read strokes that stick out of the box | `pad`, and the ends of a box widen to take in ink that touches them | Strokes that reach past the widening limit |
| Guess the content from the size of the box | Nothing | The length of a box shows roughly how many characters |
| Identify the person from data that was not found, or from context | No complete answer | What detection misses or does not look for needs a person to review |
| Get the original | Outside this service, which writes nothing to disk | The caller looks after the original |
| Attack the service with a hostile file | PDFs parsed in a sandbox, limits on pixels and pages, a hung worker is replaced | Image decoding is not sandboxed |

## Architecture

The service is a separate process from the OCR service. It owns no model: it asks the OCR service for a reading, finds the personal data in that reading and in the pixels, and erases it.

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph caller["Caller"]
    direction LR
    APP["Application<br/>OpenAI SDK"]
    CLI["Command line<br/>examples/redact.py"]
  end
  subgraph gw["Gateway :4000"]
    direction LR
    LL["LiteLLM<br/>keys, routing, usage"]
  end
  subgraph red["Redact service :8002, loopback"]
    direction LR
    LANE["Lane<br/>admit, or 429"] --> POOL["Worker processes<br/>one page at a time"] --> ENG["redaction package<br/>find, plan, erase, PDF"]
  end
  subgraph det["Detectors, in the worker process"]
    direction LR
    RULE["Rules from rules.toml<br/>ID, resident certificate, passport,<br/>health card, phone, e-mail, card,<br/>account, name, address"]
    COL["OpenCV<br/>red seal, erasing"]
    VIS["Apple Vision<br/>faces, barcodes"]
    RULE ~~~ COL ~~~ VIS
  end
  subgraph ocr["OCR service :8001"]
    direction LR
    RD["Character boxes<br/>layout regions: seal, image"]
  end
  caller --> gw
  gw --> red
  red -->|"in process"| det
  red -->|"HTTP, loopback"| ocr
  style caller fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style red fill:transparent,stroke:#10b981,stroke-width:1.5px
  style det fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
  style ocr fill:transparent,stroke:#f59e0b,stroke-width:1.5px
```

Worker processes, not threads, hold the pages, so a hung job is replaced without taking the service down. The service has a queue of its own, and a burst of redactions reaches OCR callers only through the OCR service's queue, which keeps its own limits.

## One page, three stages

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph input["1. Input"]
    direction LR
    URI["Data URI"] --> KIND{"Starts with<br/>%PDF- ?"}
    KIND -->|"no"| IMG["Decode image<br/>apply EXIF orientation"]
    KIND -->|"yes"| PG["Render each page<br/>at dpi ÷ 72"]
  end
  subgraph read["2. Read and find"]
    direction LR
    OCR["OCR service<br/>lines, character boxes, regions"]
    TXT["Text rules<br/>on the reading"]
    LAY["Layout regions<br/>seal, image"]
    CLR["Red ink<br/>on the pixels"]
    FV["Faces, barcodes<br/>Apple Vision"]
    OCR --> TXT
    OCR --> LAY
    TXT ~~~ LAY ~~~ CLR ~~~ FV
  end
  subgraph paint["3. Erase"]
    direction LR
    BOX["Boxes: widen by pad<br/>merge, count"] --> FILL["Black, or the paper<br/>around it, in a new image"] --> OUT["PNG, or a PDF rebuilt<br/>from the page pictures"]
  end
  input --> read
  read --> paint
  style input fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style read fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style paint fill:transparent,stroke:#10b981,stroke-width:1.5px
```

A PDF is never edited in place. Text hidden under a black box would still be there, so every page becomes a picture, is erased, and the pictures are put together into a new document. Pages are handled one after another and only the finished one-page PDF is kept, so a long document does not sit in memory as pictures.

```mermaid
---
config:
  look: neo
  sequence:
    actorMargin: 24
    width: 120
---
sequenceDiagram
  autonumber
  participant C as Caller
  participant G as Gateway
  participant R as Redact service
  participant O as OCR service
  C->>G: redact request, image or PDF
  G->>R: Forward
  alt queue full
    R-->>G: 429
  else admitted
    loop each page
      R->>O: Page picture
      O-->>R: Lines, character boxes, regions
      R->>R: Find, plan, erase
    end
    alt OCR or Vision could not do its part
      R-->>G: 503, no image
    else all pages done
      R-->>G: New image or PDF, findings without values
    end
  end
  G-->>C: Reply
```

## Detection

| Kind | Method | What decides | Known misses |
| :--- | :--- | :--- | :--- |
| `tw_id` | Pattern on the text | The check digit | An ID the reading got wrong |
| `phone` | libphonenumber, and a pattern for what is shaped like a Taiwan number | The numbers that exist in Taiwan's plan: mobile, landline, toll-free, in brackets or with an extension | A number split across two lines |
| `email` | Pattern | The format | An address split across two lines |
| `card` | Pattern | Luhn, from python-stdnum | A number that does not pass Luhn, such as one misread |
| `account`, `name`, `passport`, `health_card`, `arc` (old kind) | The value after a label, on the same line or in the next cell | The label | A value with no label; a labelled name longer than four characters |
| `name` | Apple's on-device model, asked beside the rules | The model | A nickname or an unusual name; a name broken over two lines |
| `arc` (new kind) | Pattern | The check digit, with 8 or 9 where a national ID has 1 or 2 | A number the reading got wrong |
| `address` | Pattern | A road (路, 街, 大道) followed by a number ending in 號, with the county, district, village, section, lane, alley, floor and room around them when written | An address with no road or no 號, such as one that names a village only |
| `seal`, `image` | Regions from the layout model | The model | Anything the model does not class as a seal or a picture |
| `red_seal` | Colour on the pixels | A hue within 16° of pure red, with enough saturation, in a compact patch of stamp size | Blue and black stamps, and a stamp too faded to be saturated; paints a red logo, a red text block or a reddish part of a photo of the same size |
| `faces`, `barcodes` | Apple Vision | The framework; a barcode's payload is never read | Whatever Vision does not detect |

Details that matter when changing a detector:

- **What is looked for is data.** The patterns, the labels, the names of fields, the words an address is made of and the table of the ID check are in [`rules.toml`](../../services/redact/src/redaction/rules.toml); `detect.py` is the engine that reads it. A file named by `REDACT_RULES_FILE` adds rules, labels and checks to them, and nothing in it replaces or removes one. A rule that cannot be used stops the service at start, naming the file and the rule.
- **Text is normalised first.** NFKC folds full-width digits and letters, and every folded character keeps its original position, so a box lands on the characters that were read, not on the folded string.
- **Boxes follow the characters.** Character boxes from the reading end a few pixels off. A box is widened along the line by the larger of `pad` and a share of the character height, and by `pad` across it. The direction of the line is read from the character boxes, not from a flag, so sideways and vertical text are painted too.
- **A form's cells are paired.** A line that is only a label takes the value in the cell to its right on the same row; in a row of headings, the value under the heading. A heading is never a value, a label with an empty cell beside it takes nothing, and the number of a company (統一編號) is not looked for at all: it is public, and it stays.
- **Boxes take in what sticks out.** After the boxes are placed, each is widened at its ends by up to 10 pixels to take in ink that touches it, a gap of one pixel bridged, and it stops at a ruled line. A sliver of a stroke left outside a box would still be readable.
- **Boxes stop at the lines of a table.** [`rulings.py`](../../services/redact/src/redaction/rulings.py) finds a page's lines as long, thin, straight strokes: at least 3% of the longer side of the page and 24 pixels long, at most 0.4% of it thick, at least 30 levels of brightness off the paper, red ink left out. The margin added to a box of text stops at one (`fence`), so the box is not painted over the line or the cell beyond it, and snapping does not follow one. Where a box of text still crosses a line that goes on beyond it at both ends, the line's pixels are kept (`protected`); a line that begins or ends inside the box is part of what is erased. This is done for text only: the strokes of a barcode, a seal or a picture could be taken for lines, and those are erased whole. A line fainter than that is taken for paper, and a character that touches a line leaves a piece of it as thick as the line.
- **The ripple of a JPEG is erased with the box.** With `fill: background`, pixels within 4 pixels of a box that are off the paper's brightness by more than 8 levels and 3 standard deviations of its grain, but not by as much as ink (40), are made paper too, if they are reached from the box without crossing ink. Two pixels around ink, and every known table line, are spared. Black boxes are not given this, since the box shows where it is.
- **An address is painted whole.** A label right before it, with no punctuation, may be taken along: more is painted, never less.
- **Red is found by shape as well as colour.** Strokes and rings of one seal are joined across a small gap, then a patch counts when it is large enough in both directions, not a long thin line, holds enough red ink, and is not most of the page. A patch inside another is dropped. The constants are at the top of [`color.py`](../../services/redact/src/redaction/color.py).

## Choice of components

Every component is open source under a licence that this project, which is MIT, can ship with. The candidates in the brief this specification grew from were checked against the package and model metadata on PyPI and Hugging Face on 2026-12-21. Two of them are not under the licences the brief assumed, so they are not used. Check again before adding any of them.

| Module | Used | Licence | Why |
| :--- | :--- | :--- | :--- |
| Reading and painting the image | Pillow | MIT-CMU | Already a dependency; painting is a rectangle fill |
| Searching for colour | OpenCV (`opencv-python-headless`), NumPy | Apache 2.0, BSD-3-Clause | The industry standard for hue and connected patches; no display libraries |
| Erasing to look like paper | The same OpenCV: Telea inpainting (`INPAINT_TELEA`) | Apache 2.0 | The brief's choice. Flat paper does not need it and gets its median colour, which is cleaner. The Navier-Stokes variant is one flag away and was not compared |
| PDF to pictures, and back | pypdfium2 | BSD-3-Clause, Apache 2.0 | Renders and assembles pages without a text layer or metadata of the source |
| Traditional Chinese OCR | The gateway's own OCR service | | It already runs PP-OCR with character boxes and the layout model, so RapidOCR (Apache 2.0, the same models in ONNX) would add a second runtime to maintain with nothing gained. The service also offers `apple-vision` and `hybrid-ocr` |
| Phone numbers | `phonenumberslite` (Google's libphonenumber) | Apache 2.0 | The formats and the numbers that exist, kept up to date by its releases; the metadata of every other country is left out |
| Card number check | python-stdnum | LGPL-2.1-or-later | The Luhn check. It is imported, not copied or changed, which the LGPL allows in an MIT project; the maintainer should know it is there |
| Taiwan national ID check | A table in `rules.toml` | | No maintained, documented package for a person's number was found: python-stdnum's Taiwan module is the company number only, and the other PyPI projects are single-purpose. The table is data, and a test checks every letter against the official one |
| Other fixed-format personal data | Python `re`, from `rules.toml` | Standard library | Exact for e-mail, the labelled values and the address form; a pattern is a line in a file |
| Faces and barcodes | Apple Vision, through PyObjC | Part of macOS; PyObjC is MIT | On the device, nothing to ship; the payload of a code is never decoded |
| Names without a label | Apple's on-device model (Foundation Models) | Part of macOS | No model to bundle. CKIP Transformers and the CKIP models on Hugging Face are GPL-3.0 and are not used; Apple's `NLTagger` found 11 of 172 made-up names |
| Photos, handwritten signatures | **Not used** | | Ultralytics YOLO is AGPL-3.0. A detector under Apache 2.0 or MIT has still to be chosen and evaluated |

## Compared with mainstream designs

| Mainstream practice | Here | Trade-off |
| :--- | :--- | :--- |
| One call returns the redacted image, optionally with box coordinates (Google DLP `image.redact` and `includeFindings`) | The image or PDF, plus `findings` | Adopted; `findings` carry no content |
| Images only (DLP `image.redact` takes PNG, JPEG, BMP and SVG, and only the first frame of a multi-frame image) | Images and PDFs | Pages are split and rebuilt here |
| The caller names the kinds to find (DLP `infoTypes`) | `entities`, `visual` | Adopted |
| Each finding has a likelihood and a threshold can be set (DLP `minLikelihood`) | A rule either matches or not | Gap: no threshold to trade over-redaction against misses |
| Formats, checksums and context words together (Presidio, DLP) | Patterns, checksums, field labels | Adopted |
| Named-entity recognition for names (DLP `PERSON_NAME`, Presidio) | Apple's on-device model beside the labelled rule | Adopted, where the Mac has the model |
| Custom detectors and lists (DLP custom infoTypes, Presidio allow and deny lists) | A rules file loaded at start | Partly adopted: no per-request lists |
| Taiwan-specific kinds (the DLP list shows national ID and passport) | Also resident certificate, health card, account, Taiwan phone numbers and addresses | Built here for local paperwork |
| The output keeps the document's structure (Azure document PII) | A PDF is always rebuilt as pictures | Not adopted: better to lose selectable text than to keep anything hidden underneath |
| Processing in a cloud service | Everything on this machine | Not adopted: data does not leave |
| Saying plainly that not everything will be found (Presidio, DLP) | No guarantee either | A page that matters needs a person |

## Failure model and privacy

- **Fails closed.** The OCR service or Apple Vision not doing its part gives 503 (with `Retry-After`), a reading that does not belong to the image gives 502, and in neither case is there an image. The service never answers with less painted than was asked.
- **No data in what it says.** `findings` hold a type, a source and a box. An error from the OCR client can quote a page line, so the service replaces it with a fixed sentence and drops the original from the traceback, which is the part that crosses from a worker process.
- **No data in what it keeps.** Nothing is written to disk and no page or finding is logged; the gateway keeps usage and status only.
- **Only inline pictures.** The service never fetches an address.

## Verification

```bash
uv run --locked --project services/redact python -m unittest discover -s services/redact/tests
python3 services/redact/smoke.py
```

The unit tests need no model: the reading is faked, so they run in CI and with `scripts/test.sh` on a Mac. They cover each detector with positive and negative cases, painting (including sideways text and EXIF orientation), table lines kept and the ripple of a JPEG erased, the PDF round trip with a planted text layer and metadata, limits, the error mapping and that no secret appears in an answer or a traceback. The smoke test needs the running service and does one image and one PDF. CI's install job sends one image and one PDF through the gateway.

Checked on a development Mac with the real models on 2026-12-21:

| Check | Result |
| :--- | :--- |
| A page with name, ID, phone and address, read with `pp-ocr` | Name and three addresses painted whole, labels left readable, a delivery-note number left alone; the result read again with `dry_run` finds nothing; about a second |
| Generated pages with a table and a value written 2 to 3 pixels under a line (no OCR: the reading is made from the font), erased in both fills, with and without JPEG compression | The pixels of the line that the box crossed went from about 305 to none; the cell on the other side of the line is not painted over. With JPEG at quality 75 and `pad` 4, pixels more than 12 levels off the page without the value, outside the box, went from 25 to 1 (from 99 to 25 with no `pad`). On paper with grain 8 and quality 60 nothing changed: the ripple is below the grain, which is the point |
| A form of 12 rows in table cells, on grainy paper with a diagonal security pattern, with a red seal: name, ID, resident certificate, passport, health card, mobile, e-mail and address, erased with `fill: background` | Eight kinds and the seal erased and every cell looks unfilled, the pattern carried across it and the table lines and labels untouched; the company number, the amount and the date kept; the result read again finds nothing. A photograph on the page was not found by the layout model and stayed |
| A two-page PDF with a text layer and an author, holding a name, an ID, a phone number, an e-mail and an account number | All painted; two pages out, no text layer, no author, none of the values in the bytes; about three seconds |
| A page turned 90° and a PDF page with `/Rotate` | Painted in the right place, page size unchanged |
| A square and a round red seal | Both painted by `red_seal`, with `apple-vision` too, which has no layout model. A reddish corner of a photo on the same page was painted as well: the limit named above |
| 21 pages, a damaged PDF, OCR service down | 413, 400, 503; no output file in any case |
| The logs of both services | None of the test values |

Finding the lines of a page takes 20 ms at 1240x1754, 32 ms at 1654x2339 and 98 ms at 2480x3508 pixels. On the 12-row form below, with its pattern, shading and seal (the reading made from the font, as no OCR service was running), the result is the same pixel for pixel as before the lines were looked for: the values were a long way from them.

Erasing took 0.14 s for twelve boxes on a full A4 page at 200 dpi, plus the reading, which is the larger part of the two seconds a page takes.

Not yet checked: handwriting, whether a handwritten name or a signature is read and found at all; `hybrid-ocr` (its models are gated and were not on that machine), faces in a real photograph, and a PDF of the full 20 pages. A PDF through the gateway is checked by CI's install job, which passed on `main` on 2026-12-22.

### Recall

On 2026-12-26 the same pages were scored on the server with the model on: `name` went from 33.3 % to 100 % recall (72 of 72), every box still on personal data and none of the fields to keep touched. `evaluate_names.py`, text only, found 167 of 172 names and painted nothing in 35 texts without one. The table below is the earlier run with rules alone.

The checks above show that features work, not how good detection is. [Presidio's evaluation](https://presidio.dataprivacystack.org/evaluation/) measures precision, recall and F-beta, holds that recall matters more than precision for personal data, and suggests β = 2. `services/redact/evaluate.py` measures that way on generated pages (`score` needs the OCR and de-identification services running):

```bash
uv run --locked --project services/redact python services/redact/evaluate.py generate --out var/redact-eval
uv run --locked --project services/redact python services/redact/evaluate.py score var/redact-eval/labels.jsonl
```

The pages are Traditional Chinese with invented data: `label: value` lines, tables and sentences without labels, each clean, scanned and low-resolution, 36 pages and 432 values in all. The whole pipeline, OCR included, runs with `dry_run`, and a value counts as found only when boxes cover 99 % or more of its ink.

Results on a development Mac on 2026-12-22:

| Kind | Values | Recall (`pp-ocr`) | F2 (`pp-ocr`) | Recall (`apple-vision`) |
| :--- | ---: | ---: | ---: | ---: |
| `card` | 36 | 100 % | 1.00 | 100 % |
| `email` | 36 | 100 % | 1.00 | 97.2 % |
| `phone` | 36 | 100 % | 1.00 | 100 % |
| `tw_id` | 36 | 100 % | 1.00 | 91.7 % |
| `arc` | 36 | 83.3 % | 0.86 | 83.3 % |
| `account` | 36 | 77.8 % | 0.81 | 77.8 % |
| `passport` | 36 | 72.2 % | 0.76 | 72.2 % |
| `health_card` | 36 | 66.7 % | 0.71 | 66.7 % |
| `address` | 72 | 50.0 % | 0.56 | 50.0 % |
| `name` | 72 | 33.3 % | 0.38 | 31.9 % |
| All | 432 | 72.2 % | 0.76 | 71.1 % |

The total depends on how many hard cases were put in; what matters is the split by case (`pp-ocr`):

| Case | Found |
| :--- | ---: |
| A label the rules know stands before the value (`label: value` or table) | 240 / 240 |
| No label, but a fixed format or check digit: national ID, new-style resident certificate, phone, e-mail, card, address with a road | 66 / 66 |
| No label where the rule needs one: account, old-style resident certificate, passport, health card | 6 / 42, those six by chance matching the format of a card or a phone number |
| A name after another label: 負責人, 承辦人, 代表人, 駕駛人, 簽收人 | 0 / 24 |
| A name inside a sentence | 0 / 24 |
| An address without a road (township, village, number) | 0 / 36 |

No box was painted needlessly: every box is on personal data, and none of the 216 fields that should stay (company name, business number, amount, date, order number, weight) was touched. `apple-vision` missed five values more than `pp-ocr` with the same rules on the same pages: the difference is the reading.

The numbers show where the rules fall short, but they are **not the recall on real paperwork**: the pages are printed type, mildly degraded, without handwriting, seals over text, photographs or complicated layouts. To measure your own documents, write `labels.jsonl` in the format at the top of `evaluate.py`. A change of rules or models must not lower recall; a threshold waits for an evaluation set of real pages.

## Open decisions

| Decision | What it needs |
| :--- | :--- |
| Names without a label: is the model enough | Measuring Apple's model on a test set of real layouts and handwriting; a Mac without it still has the gap |
| Names after other labels (負責人, 承辦人 and so on) | The labels added to the name rule in `rules.toml`, checking that what is not a name after them, such as a company, is not painted |
| Addresses without a road | Address detection for township and village plus house number |
| Handwritten signatures and photos | A detector under a permissive licence, and evaluation pages with handwriting and photographs |
| Allow list, deny list, custom patterns | A request field and a place to keep them |
| Documents longer than the page limit | The asynchronous [Documents API](documents-api.md) does not de-identify yet |
| An evaluation set of real paperwork and a bar for detection | Labelled pages close to the real documents in layout and handwriting; only generated pages are measured so far, see [recall](#recall) |
| Likelihood scores and a threshold | A score per rule and a threshold in the request |
| The rules version in the answer | A hash of the built-in and added rules files, so a reviewer knows which were used |

## Sources

Mainstream practice and the law were checked on 2026-12-22; read the originals again before relying on them.

- [Google DLP: `image.redact`](https://docs.cloud.google.com/sensitive-data-protection/docs/reference/rest/v2/projects.image/redact)
- [Google DLP: infoType list](https://docs.cloud.google.com/sensitive-data-protection/docs/infotypes-reference)
- [Google DLP: `content.deidentify`](https://docs.cloud.google.com/sensitive-data-protection/docs/reference/rest/v2/projects.content/deidentify)
- [Presidio: Image Redactor](https://presidio.dataprivacystack.org/image-redactor/)
- [Presidio: evaluation](https://presidio.dataprivacystack.org/evaluation/)
- [Azure: PII detection](https://learn.microsoft.com/en-us/azure/ai-services/language-service/personally-identifiable-information/overview)
- [NIST SP 800-188](https://csrc.nist.gov/pubs/sp/800/188/final)
- [Enforcement Rules of the Personal Data Protection Act (Chinese)](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=I0050022)
