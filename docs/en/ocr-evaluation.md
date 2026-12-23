# OCR evaluation

**English** · [繁體中文](../zh-TW/ocr-evaluation.md)

Character error rate (CER, lower is better) of each model by layout. Measured on an M4 Pro, checked 2026-12. Except in [The third reading only confirms](#the-third-reading-only-confirms-pp-ocrv6), the `hybrid-ocr` figures were taken before the third-reading rule changed and have not been measured again with the new one. The architectures that were compared are in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md#1-選定的架構與依據) (Traditional Chinese).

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

## Low confidence

`pp-ocr` reads once, so nothing shows when it is wrong; lines with a confidence below 0.5 are therefore marked for review. The limit was measured on 985 lines of the Traditional Chinese part of MDPBench (lines of 3 characters or more; a line counts as wrong when its text is not in the reference, 242 lines):

| Limit | Lines marked | Of those, really wrong | Wrong lines found |
| ---: | ---: | ---: | ---: |
| 0.3 | 9% | 91% | 85 of 242 |
| **0.5** | 13% | 84% | 108 of 242 |
| 0.7 | 29% | 51% | 147 of 242 |
| 0.9 | 44% | 41% | 177 of 242 |

Above 0.5 most of the extra lines are right. It found 16 of the 18 wrong lines on handwritten pages, 43 of 60 in vertical text and only 38 of 153 in print. **More than half of the wrong lines have a higher confidence: no mark does not mean right.**

`hybrid-ocr` uses the same limit on top of comparing its two readers; its effect there was not measured.

## Print

| Images (count) | `pp-ocr` | `hybrid-ocr` |
| :--- | ---: | ---: |
| Synthetic documents, scan (14) | **0.11%** | 0.16% |
| Synthetic documents, blurred (14) | **0.43%** | 0.82% |
| Public government review guideline, clean (24) | 2.26% | **2.20%** |
| Public government review guideline, scan (24) | 1.70% | **1.69%** |
| Public government review guideline, blurred (24) | 3.50% | **3.11%** |

For volumes of print `pp-ocr` is enough; what `hybrid-ocr` adds is handwriting and review marks.

## Every line is padded on its own

The width of the input for PP-OCRv6 depends on the line alone, so a line does not read differently because of other lines on the page. It used to be padded to the widest line of its batch, and a handwritten 一般 was sometimes read as —一般.

Both ways were compared on 2026-12-23 on 2,524 lines (963 in 103 Traditional Chinese images of MDPBench, 1,561 in 50 made-up forms): 2,185 and 2,183 lines were right, which is no difference; the CPU time of the reader went from 595 to 365 seconds (other work ran on the machine; both ways read each page in turn). 39 lines read differently, mostly in punctuation and spaces. This makes results repeatable, not more accurate.

## The third reading is for Chinese lines only

Not every disputed line goes to the full model, only lines that are mostly Chinese: on codes and numbers the generative model turns `0` into `O` and drops digits. The table counts lines without a review mark that do not match the truth.

| Images | All disputed lines sent | Chinese lines only |
| :--- | ---: | ---: |
| Synthetic documents, blurred | 10 | 3 |
| Guideline, clean | 135 | 110 |
| Guideline, scan | 123 | 89 |
| Guideline, blurred | 83 | 75 |

The six handwriting groups have the same error rates under both rules.

## The third reading only confirms PP-OCRv6

A line is settled only when the third reading is the same as PP-OCRv6's. In every other case the line keeps the result and the marks of the dual read; the third text appears in `readings` for the person who checks, never in the result.

This rests on a measurement of 2026-12-23 on the 38 Traditional Chinese pages of [MDPBench](https://huggingface.co/datasets/Delores-Lin/MDPBench): the three readings of every line were stored and compared with the truth. The table covers the 151 whole pages and photos of pages; brackets are 95% intervals, resampled by original page.

| What the third reading said | Lines | Line wrong once adopted by the earlier rule |
| :--- | ---: | ---: |
| The same as PP-OCRv6 | 272 | **19%** [14, 25] |
| The same as Flash only | 127 | 61% [49, 75] |
| Part of each | 37 | 59% [44, 78] |
| Neither | 1,001 | 90% [86, 94] |

The earlier rule settled the first three without a mark, and in the fourth used the third text and kept a mark. The same readings under the current rule:

| Images (count) | CER, earlier → current | `pp-ocr` | Wrong lines without a mark, earlier → current | Lines to review, earlier → current |
| :--- | ---: | ---: | ---: | ---: |
| Cropped blocks (376) | 4.5% → **3.1%** | 3.1% | 104 → **83** | 21.0% → 24.9% |
| Whole pages (38) | 5.9% → **4.5%** | 4.3% | 256 → **230** | 17.3% → 19.4% |
| Photos of pages (113) | 11.5% → **8.2%** | 6.6% | 528 → **454** | 31.2% → 34.0% |

The price is 2 to 4 percentage points more lines to review.

- **On these images the text of `hybrid-ocr` is no more accurate than that of `pp-ocr`**, and on photos it is 1.5 points worse [0.4, 3.5]. What it adds is the marks.
- The rule was chosen on the same data, so the gain may be overstated.
- The readings come from version `0f26037`, in which Flash could still write Simplified forms.
- Lines that all three readers got more than half wrong cannot be matched to the truth and are left out.

## Writing under a red stamp

Synthetic registration forms: names in handwriting fonts under randomly placed round approval stamps, date stamps and square seals, with faint and opaque stamps, photos in uneven light, blue pen, pink paper, forms printed in red and stamps over print. The same 79 pages were read before and after [taking stamps off](ocr-models.md#writing-under-a-stamp) (M5 Max, 2026-12-23). A cell is right only when its whole text is; "no mark" is a wrong value with no call for a review.

| Field values (cells) | Measure | `pp-ocr` before → after | `hybrid-ocr` before → after |
| :--- | :--- | ---: | ---: |
| Under a red stamp (472) | Right | 13 → **452** | 18 → **450** |
| Under a red stamp (472) | Wrong, no mark | 288 → **2** | 113 → **2** |
| No stamp, handwriting (220) | Right | 214 → 214 | 213 → 213 |
| No stamp, print (296) | Right | 296 → 296 | 294 → 294 |
| Red pen (48) | Right | 48 → 48 | 48 → 48 |

Of the 459 cells `pp-ocr` got wrong before, about a third (147) had the line itself right and the stamp's own characters in the field value; in the others that line was wrong too.

- **Low table rows**: another 79 pages have rows 130 pixels high instead of 230, so that stamps and writing touch the ruling lines. Of the 472 cells under a stamp, 449 were right instead of 74 with `pp-ocr` and 443 instead of 74 with `hybrid-ocr`; wrong without a mark went from 217 and 59 to 0. Of the 48 cells in red pen, 42 were right instead of 41 with either engine.
- **Time**: the same page read in turns with and without this step, three times each, took 2.08 s and 2.12 s without a stamp on it, and 2.4 s became 3.4 s with stamps, because the detector runs again (`pp-ocr`, medians, on a machine that was doing other work).
- **Still wrong**: a line under a stamp that breaks into pieces, printed text beside it that is joined on, look-alike characters (勳 read as 動, 筱 as 後). All of these are marked for review. Of the 2 without a mark, one has a very faint stamp that was not found, so its characters joined the value; in the other the last character of the name lies wholly under the stamp and was not read.
- **A red table**: on another 16 forms photographed on a red table, 1 of 83 cells under a stamp was right before and 78 after, and the wrong ones are marked. The rules were changed after looking at some of these pages, so this figure is optimistic.
- **Doubtful lines read three more times** (lines under a stamp that `pp-ocr` reads with a confidence below 0.7): in four more sets of these forms 9 lines with a name went from wrong to right (楊齊雨 to 楊育雨, for one) and 1 from right to wrong, all of them still marked. Two of the sets served to choose the method; in the two that did not, the field values `hybrid-ocr` got right went from 827 to 829 of 884. The table above was measured before this step. Lines without a stamp are left out: a narrower line sometimes loses a character, and those lines are not always marked.
- **Magazine pages get slightly worse**: in the Traditional Chinese part of MDPBench, 20 of 531 images changed, mostly because a coloured background or title was taken for a stamp, and the wrong characters on these 20 (8,312 characters) went from 5,612 to 5,642 (`pp-ocr`).

## Missing stamps

Synthetic forms with places to be stamped: rows with the label beside or on top, room under the label in the same cell, and labels outside a table. A place holds a round, square or solid red stamp, sometimes over a name, or nothing, a name in black or red pen, or red print. Eight kinds: plain, photographed, faint stamps, large stamps, pink paper, a red title, and forms printed in red, also photographed. `pp-ocr`, 80 pages made after the rules were set, everything on them made up:

| What is there | Places | `stamped` | `missing` | `unknown` |
| :--- | ---: | ---: | ---: | ---: |
| A stamp | 191 | **178** | 6 | 7 |
| No stamp | 301 | **0** | 291 | 10 |
| Label not on the form | 80 | 0 | 0 | 80 |

- **No place without a stamp passed for stamped**, among them 65 with a name in red pen and 71 with red print. The 13 stamps that were not credited all have `review` set.
- **Photographs are the hardest**: of the 17 places that came out as `unknown`, 16 were on photographed pages, mostly because the label was not read or the table was cut wrongly.
- **Two earlier sets of 40 and 80 pages** were used to find mistakes and change the rules. They now give 253 of 267 stamps, and none where there is none.
- **Tables gain from it too**: the frame of a square stamp used to pass for a table cell. With it left out, 9 of the 80 pages give more form fields than before, and one photographed page lost two.
- **Blue stamps** were measured on another 80 pages of the same eight kinds, with the stamps, the pen, the print and the forms in blue, and with two more things that are no stamp: a signature, and a name circled by pen. Of 95 stamps with an outline **86** came out as `stamped`, and of 352 places without a stamp **none**. Seven of the 9 missed ones are faint. Of 45 solid blue seals only 2 came out as `stamped`: a solid blue patch counts as print. Everything missed has `review` set.
- **Red stamps, once more with these places**: 40 new pages gave 78 of 78 stamps, and none in 168 places without one.
- **What a set of 40 pages in each colour, looked at before, brought to light**: a stamp whose own text ends in 章 was taken for the label of another place, a pale solid seal for a sticky note, and a label in a cell printed in red for a stamp. All three were changed before the pages above were made.
- **Pages without forms**: of the 531 images in the Traditional Chinese part of MDPBench, 27 have something red and 16 something blue that passes for a stamp, mostly large coloured characters.
- **Time**: 0.06 to 0.11 s more for a page of 1654 × 2339 pixels.
- **Not measured**: scans of real stamped forms, and hand-made stamps with a worn border. Try it on your own forms before you rely on it.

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

## Pages with their lines close together

When the lines stand about as close as the characters in them, spacing alone does not tell rows from columns: the detection model puts boxes around columns that are none, or its boxes grow together both ways, and the paragraph comes out as nonsense. `pp-ocr` and `hybrid-ocr` deal with that in four steps:

1. **A tangle is looked at again**: the page is pressed to half its width (half its height, on a page that is mostly columns) and that part is exchanged; what is still tangled gets one more look at 40% (`services/ocr/src/pipeline/detector.py`).
2. **The words decide the direction**: what PP-OCRv6 read is put together both ways, and the word splitter built into macOS counts the characters that stand in words. Read the right way most of them do, read the wrong way few (`services/ocr/src/pipeline/direction.py`).
3. **Lines that run the wrong way are cut and read again**, and a column found in pieces becomes one. A label down the side of a table makes words of its own and is left alone, and cells beside each other are not joined.
4. **Two lines one under the other never count as one row** when the lines are put in order (`services/ocr/src/pipeline/layout.py`).

Wrong characters with `pp-ocr` (2026-12-23). "Changed" are the pictures that any of these steps changed; characters and errors are of those only:

| Pictures | Changed | Characters | Wrong, before → after |
| :--- | ---: | ---: | ---: |
| Government pages not used for choosing the method: 143 pages of 34 PDFs, 425 pictures | 64 | 41,174 | 2,688 → 654 |
| Of these, from the slide deck with the hardest slides, 113 pictures | 23 | 5,621 | 2,215 → 187 |
| The 4 hardest slides, each clean, scanned and photographed | 12 | 5,313 | 2,582 → 164 |
| Traditional Chinese part of MDPBench, 531 pictures | 67 | 43,700 | 23,745 → 19,307 |

The method was chosen on the last two rows and on the table below, so those figures are optimistic. On the pages not used before, nearly all of the gain is in that one deck; in the 312 pictures of the other 33 PDFs not one line was turned, and the errors went from 473 to 467. In MDPBench 10 pictures got worse, by 80 characters together; 8 of them were looked at one by one: they are photos, the characters are the same, and lines side by side come in another order.

Whole pages drawn with real sentences, the space between characters and between lines each from 2% to 70% of the height of a character, 100 pages:

| Direction | Characters | Wrong, before → after |
| :--- | ---: | ---: |
| Rows | 7,911 | 49.0% → 1.7% |
| Columns | 7,682 | 37.3% → 5.7% |

- **Time**: finding the direction takes about 1% of the time of a page. Where a page is looked at again, detection takes about 1.5 times (one more look) to 1.9 times (two more) as long; lines that are read again come on top.
- **Not solved**: with fewer than 8 Chinese characters in a paragraph, or without words (numbers, codes, other languages), there is nothing to go by and the detection model's direction stands. On photos with distorted characters or bent lines some paragraphs stay tangled.

## Method

The 74 handwriting images are composed from a public [Traditional Chinese handwritten character set](https://github.com/AI-FREE-Team/Traditional-Chinese-Handwriting-Dataset) (CC BY-NC-SA 4.0, not included here) into lines, columns, forms and pages with known text. Photos are simulated with tilt, uneven light, blur, noise and JPEG compression. "Touching characters" overlap each other, the closest thing to joined-up writing in the set. The printed pages are synthetic documents and pages of a public government publication rendered to images, degraded the same way.

## What these numbers do not say

**They are not the accuracy on your documents**: composed characters have no joined strokes, synthetic layouts and sentences are simple, and the arbitration thresholds were chosen on images of this kind. Measure your own samples before relying on the output:

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

`labels.jsonl` has one image per line: `{"image": "page.png", "text": "the full ground truth"}`.
