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

## Image quality

The [`quality`](document-format.md#image-quality) of each page is measured on the image as it came, with no model. Of the eight defects Google Document AI names, six are measured: text too small, blurry, faint, dark, noisy, and text cut off by the edge of the image; glare and a document cut off as a whole are not. A page that is faint or dark is corrected before it is read; `pp-ocr` and `hybrid-ocr` also look closer at, or enlarge, a page whose writing is too small, and set a page that lies aslant straight by the lines found on it; the rest is only reported.

Corrections and limits come from one set of measurements (2026-12-23): nine clean pages of horizontal print from the Traditional Chinese part of MDPBench (8,970 characters), made worse one way at a time; error rates are over the nine pages together. Clean, `pp-ocr` gets 600 characters wrong (6.7%), 290 of which are characters it read that the ground truth does not have (171 of them on one page); a little degradation finds fewer lines (36 a page on average instead of 39) and brings the error rate down to about 4.5%, so for `pp-ocr` anything between 4% and 7% is no difference. `apple-vision` has 6.1% on the clean pages.

**Faint or dark** (`preprocess.full_range`, on by default): a page whose darkest and lightest level are less than 35% of the range apart has its levels spread over the whole range before it is read. Each cell is "faded scan / photo with too little light": the first fades the writing towards the paper, the second darkens the whole page, both with a little noise and stored as JPEG. 100% means that no line was found, and — that it was not measured.

| Contrast between writing and paper (range = 1) | `pp-ocr` uncorrected | `pp-ocr` shipped | `apple-vision` uncorrected | `apple-vision` shipped |
| ---: | ---: | ---: | ---: | ---: |
| 0.30 | 4.7 / 4.5% | 6.2 / 6.1% | — | 6.2 / 6.2% |
| 0.20 | 11.4 / 11.4% | **6.2 / 5.9%** | 6.1 / 6.0% | 6.3 / 6.2% |
| 0.15 | 46.7 / 100% | **5.7 / 5.4%** | — | 6.2 / 6.4% |
| 0.12 | 100 / 100% | **4.9 / 4.7%** | 5.8 / 5.7% | 6.2 / 6.4% |
| 0.07 | — | 4.3 / 4.9% | 34.1 / 16.0% | **6.6 / 7.0%** |
| 0.05 | — | 5.5 / 9.6% | 46.7 / 34.9% | **7.3 / 7.6%** |
| 0.035 | — | 12.5 / 100% | 68.5 / 55.1% | 12.1 / 55.1% |
| 0.025 | — | 66.5 / 100% | — | 66.0 / 69.5% |

- **`pp-ocr` needs the correction from a contrast of 0.2 down**, and at 0.12 its detector finds no line at all; with the levels spread it reads about as well as a clean page down to 0.07. Apple Vision manages by itself down to 0.12 and needs it just the same below.
- **The 0.30 row does not get worse**: spread out, the page reads like the clean one (6.7%), with the characters the ground truth leaves out found again.
- **Where it ends**: on the dark page of contrast 0.05 the noise is spread out too, and `pp-ocr` finds 82 lines a page on average where a clean page has 39, the rest being noise, with 9.6% of the characters wrong. A page whose levels differ by no more than its noise is left alone (an empty sheet, spread out, would show its noise as writing), so the dark page of contrast 0.035 stays as it is, is not read, and is reported as `dark` with a score of 0; of the faded pages of contrast 0.025, six are taken for empty sheets and have `quality: null`.

**Text too small** (`preprocess.enlarge_below: 12`, `enlarge_to: 20`; `pp-ocr` and `hybrid-ocr` only): when the detector sees the median line lower than 12 pixels, it looks again so that it sees the lines about 20 pixels high, at most 3 times closer. Of a page with a side over 2,048 pixels the detector sees a reduced copy, so that page is first reduced less (next paragraph); only a page it already saw in full is enlarged, then detected and read again, up to `preprocess.max_side` (4,000 pixels). Boxes are given in the pixels of the original. Line height is `quality.text_height`: around the same writing, Apple Vision draws its boxes about 1.4 times as high as the detector.

| Page reduced to | `pp-ocr` line height | Not enlarged | Enlarged (shipped) | `apple-vision` line height | `apple-vision` |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100% | 36 | 6.7% | 6.7% | 51 | 6.1% |
| 50% | 19 | 5.8% | 5.8% | 27 | 6.2% |
| 40% | 14 | 5.5% | 5.5% | 21 | 7.4% |
| 33% | 12 | 5.7% | 5.6% | 19 | 9.2% |
| 27% | 11 | 9.4% | **5.9%** | 15 | 13.7% |
| 22% | 10 | 19.2% | **9.7%** | 13 | 38.1% |
| 18% | 8 | 41.3% | **20.3%** | 11 | 46.4% |
| 15% | 7 | 59.3% | 36.2% | 10 | 86.8% |

- **What it costs**: such a page is detected once more, 0.7 to 0.9 s a page (2.4 s where it took 1.6 s, for one). A page with lines of 12 pixels and more is not affected: the lines found at the first look are the ones that are read, and it is not looked at twice.
- **Three times larger is no better than twice** (6.1% both for lines of 11 pixels, 10.1% against 10.2% for lines of 10, measured with the page enlarged before the pipeline), so the target is 20 pixels.
- **Pages that enlarging cannot save are only reported as `text_too_small`**: lines of 8 pixels and less still come out a fifth wrong and more when enlarged, and have to be scanned again.
- **Apple Vision is given no enlargement**: read from a page enlarged twice, the pages reduced to 22% and 18% went from 38.1 and 46.4% to 21.9 and 39.8%, which is still of no use, and the pages that can be read gained one point (33%: 9.2 → 8.2%, 27%: 13.7 → 12.6%), which is not worth reading every such page twice.

**Small writing on a large page**: the detector takes 2,048 pixels a side at once, and a larger page is reduced for it, the writing with it; on a long screenshot, a long receipt or a screenshot of a high-resolution screen, writing that could be read is then not found. Where the lines come out lower than 12 pixels, such a page is now looked at in pieces: none larger than 2,048 pixels, neighbours sharing 128 pixels and each kept up to the middle of what it shares, joined into one probability map of the page on which lines are found as ever, so it takes no more memory than any other page. Measured on the pages reduced to 33% and 50% above, set one under the other into a long page:

| Page (pixels) | Line height | As the detector saw it reduced | Before | Shipped |
| ---: | ---: | ---: | ---: | ---: |
| 741 × 1,021 (1 page) | 12 | 12 | 5.6% | 5.6% |
| 741 × 3,063 (3 pages) | 13 | 9 | 11.3% | **5.0%** |
| 741 × 4,084 (4 pages) | 13 | 7 | 26.2% | **6.2%** |
| 606 × 2,508 (reduced to 27%, 3 pages) | 11 | 9 | 13.5% | **6.1%** |
| 1,122 × 4,644 (reduced to 50%, 3 pages) | 19 | 8 | 10.2% | **4.9%** |
| 1,122 × 6,192 (reduced to 50%, 4 pages) | 19 | 6 | 28.6% | **5.9%** |

- **As good as looking at the whole page at once**: with the detector's limit simply raised to 4,096 pixels the same six pages give 5.6, 5.3, 6.1, 6.1, 4.9 and 5.9%, but a page of 4,096 × 2,971 pixels then takes 6.4 GB (1.7 GB at 2,048 × 1,486) and 8.4 s a look.
- **Pieces only where they are needed**: the same image looked at whole and in pieces does not give the same probability map, however far from a cut (the model goes by more than the pixels nearby). Pages of ordinary size forced into pieces of 1,024 pixels go from 6.7% to 6.8% for the nine pages of horizontal print, and from 21.7 and 26.4% to 22.7 and 27.5% for the vertical pages and their photos; joining the pieces by the larger value or by a ramp across what they share was no better. So a page whose writing is large enough is reduced and looked at whole, as before.
- **Real pages do not need it**: 35 of the 152 MDPBench images have a side over 2,048 pixels, and the lowest lines the detector sees on any of them are 16 pixels; with the limit raised to 4,096 pixels the error rate over all of them is 39.96% against 39.94%, at 5.8 s a page instead of 3.8 s.
- **What it costs**: such a page is detected once more, and that time in full: for the pages of 741 × 4,084 and 1,122 × 4,644 pixels the reduced look takes 1.0 to 1.5 s of CPU time and the look in pieces 4 to 8 s, about what one look at an A4 page takes; more lines are found, and reading them takes longer too. On the largest kind of page (3,705 × 4,084 pixels, 20 copies of the pages reduced to 33% side by side, about 20,280 characters) 543 lines were found and 15,912 characters read before, with a peak of 1.8 GB for the process; now 692 lines are found and 20,707 characters read, with a peak of 2.2 GB.
- **What is left**: a page is reduced to 4,000 pixels a side before it enters the pipeline, so on a screenshot longer than that the writing still shrinks; and a page on which the first look finds no line at all is not looked at again.

**A page that lies aslant** (`preprocess.deskew`; `pp-ocr` and `hybrid-ocr` only): every line is straightened by itself before it is read, so the writing of a slanted page is read, but its line boxes overlap and the reading order comes out wrong. The skew used to be estimated from the ink of the whole page alone, up to 10 degrees; now the lines found are looked at too: where a page has at least 3 lines and their median, each counting for as much as it is long, still runs 3 degrees or more off, the page is turned by that angle (anything up to 45 degrees either way) and detected again. The 114 photographs of MDPBench by what was left of their slant after the old correction; the numbers are percentage points of errors more than the scan of the same page has (median):

| Slant left | Photos | Before | Shipped |
| ---: | ---: | ---: | ---: |
| under 1° | 70 | +0.9 | +0.9 |
| 1° to 2° | 19 | 0.0 | 0.0 |
| 2° to 3° | 7 | +3.6 | +3.6 |
| 3° to 5° | 6 | +4.8 | +4.0 |
| 5° to 10° | 3 | +18.2 | +5.8 |
| 10° to 20° | 3 | +36.8 | +49.5 |
| 20° and more | 6 | +25.6 | **+1.2** |

- **The 18 pages that are turned** (photographs all, 12,108 characters) go from 6,131 characters wrong to 5,168 (50.6 → 42.7%): 12 get better and 6 worse, 3 of those by 0.3 to 1.3 points, 2 by 2.6 and 8.7 (the latter a slide of fractions, where the pieces of the formulas come in another order) and 1 from 34.9% to 89.9% (see the next point). The photographs of plain text go from 17.2% to 13.6%, and the 11 whose file names say they were taken aslant (oblique) from a median of 22.3 points more than their scans to 5.8.
- **The one that got much worse was taken for sheets that overlap**: a wrinkled exam paper, 18 degrees off. Once it was turned, a wrinkle in the paper passed for the edge of another sheet lying on top, and the lines inside were read apart; that is what makes the 10° to 20° row worse. [Sheets that overlap](ocr-models.md#receipts-and-notes-that-overlap) are looked for on the page once it is straight. The mistake did not come from the turn: of the 96 photographs that are not turned, 9 had such an "upper sheet" found on them as well (none of the 38 scans), and of the 18 that are turned 2 had one before the turn and 3 had one after it; no picture of the set shows one sheet on another. The rule that finds sheets has since been changed (below): this page now reads at 35.2%, and the 18 turned pages come to 4,744 characters wrong (39.2%). The table and the other numbers of this list are from before that change.
- **The other 134 are unchanged**: the same text and the same line boxes as before. On the 38 scans the lines run 0.7 degrees off at most, so a limit of 3 degrees does not touch them.
- **The ink of the whole page misleads on photographs**, where the table or the grass around the sheet counts too. The old correction turned 10 of the photographs, 3 of them wrongly, by up to 6 degrees too far; the lines now turn such a page back (from 3 degrees on).
- **What it costs**: a page that is turned is detected all over again, and one with lines so close that it is looked at pressed together has those looks repeated as well, so finding its lines takes about twice as long (for 6 of them, measured in one process, 3.7 to 7.5 s where it took 1.5 to 4.5 s). A whole page of these 18 took 6.9 s on average where it took 6.6 s, the faster reading making up for most of it (in the same measurement the other 134 took 3.6 s where they took 6.6 s). The turned page has a larger frame around it, so the detector looks at up to a quarter more pixels. A page less than 3 degrees off is not looked at twice.
- **Not solved**: the 10° to 20° row also holds a financial report that stands on its head: which way up it is was not found, and it is 90% wrong before and after. The 5° to 10° row holds a curved page of a book (42.8 → 45.4%, its scan 16.5%), which a turn does not flatten.

**A wrinkle taken for the edge of a sheet** (`pp-ocr` and `hybrid-ocr`): [sheets that overlap](ocr-models.md#receipts-and-notes-that-overlap) are found by their edges, faint straight lines, and on a photograph wrinkles, the stripes of a photographed screen and the grain of a table draw such lines too. No picture of MDPBench shows one sheet on another, yet an upper sheet was reported on 11 of the 114 photographs (none of the 38 scans), and what lay inside it was read apart from the rest. A real edge differs in that the paper beside it is flat. A rectangle now counts only when at most a fifth of the blank paper from 8 to 52 pixels beside its edges, all of them together, shows marks of its own; on those 11 photographs no rectangle had less than 27%. Measured with `pp-ocr`:

| | Before | Now |
| :--- | ---: | ---: |
| Photographs with an upper sheet (of 114) | 11 | 0 |
| Characters wrong on those 11 (of 8,962) | 6,194 (69.1%) | 3,889 (43.4%) |
| Character error rate over all 152 pictures (111,848 characters) | 39.35% | 37.29% |

- One more photograph, on which only the look before it was turned by its lines had found a sheet, differs by 2 characters. The text of the other 140 pictures is the same as before.
- **What it costs**: a sheet that is crumpled itself, or lies on a crumpled one, is not taken apart any more. The set has no picture of sheets that overlap, so this was measured on 684 pictures made by laying a piece of one scan on another, with a faint or very faint edge or a soft shadow, with and without grain: the rule before found the upper sheet on 216 of them, the new one on 214.
- The rules for sheets were made on scans of real receipts, and this one has not been measured on them.

**Defects that are only reported**: blur is Gaussian blur and noise is Gaussian noise, the number being the standard deviation (pixels, grey levels). In brackets, how many of the nine pages were given the defect.

| Made worse by | `blur` / `noise` measured (median of `pp-ocr`) | `pp-ocr` | `apple-vision` |
| :--- | ---: | ---: | ---: |
| Blur 2 | 0.05 | 4.7% (0) | 7.7% (2) |
| Blur 3 | 0.08 | 6.2% (3) | 16.9% (9) |
| Blur 4 | 0.11 | 10.7% (9) | 37.3% (9) |
| Blur 5 | 0.14 | 21.9% (9) | 64.3% (9) |
| Page reduced to 50%, then blur 1.5 | 0.06 | 6.6% (2) | 21.7% (8) |
| Page reduced to 50%, then blur 2 | 0.10 | 12.2% (8) | 37.9% (9) |
| Noise 70 | 0.15 | 4.8% (0) | 7.5% (0) |
| Noise 100 | 0.22 | 4.9% (1) | 9.2% (5) |
| Noise 140 | 0.32 | 8.8% (8) | 17.4% (9) |
| Page reduced to 40%, then noise 20 | 0.06 | 5.0% (0) | 8.9% (1) |
| Page reduced to 40%, then noise 35 | 0.10 | 6.8% (1) | 10.9% (8) |
| Page reduced to 40%, then noise 50 | 0.15 | 9.1% (9) | 18.0% (9) |

**The limits** (`LIMITS` in `services/ocr/src/pipeline/quality.py`) are those of the engine that reads the page; each cell is "no loss / clearly worse". The score runs in a straight line between the two and is that of the worst measure; a measure below 0.5 is listed in `defects`.

| Measure | `pp-ocr`, `hybrid-ocr` | `apple-vision` | Defect |
| :--- | ---: | ---: | :--- |
| `text_height` (pixels) | 12 / 9 | 22 / 15 | `text_too_small` |
| `blur` | 0.07 / 0.11 | 0.04 / 0.08 | `blurry` |
| `contrast` | 0.07 / 0.03 | 0.06 / 0.02 | `faint`; `dark` where the paper is below 0.5 |
| `noise` × 32 ÷ `text_height` | 0.12 / 0.24 | 0.09 / 0.20 | `noisy` |
| `cut_off` | 0 / 0.2 | 0 / 0.2 | `text_cut_off`; chosen, not measured |

- **Noise is graded for the size of the writing**: the same noise hurts small writing first (noise 50 gives 4.7% on lines 43 pixels high and 9.1% on lines of 21), so it is multiplied by 32 ÷ line height before it is graded; the `noise` reported is the value as measured.
- **The limits follow the settings**: the `contrast` of the table was measured with `full_range` on. With it off a page is read as it came, and one of contrast 0.2 is read badly, so the limits for a page read as it came apply (`AS_IT_CAME`): 0.28 / 0.15 for `pp-ocr` and 0.10 / 0.05 for `apple-vision`, from the two uncorrected columns above. `hybrid-ocr` finds its lines and makes its first reading as `pp-ocr` does and is graded by the same limits; they were not measured again for it.
- **Corrections not adopted**: sharpening (unsharp mask, radius 2, amount 1.5) took `pp-ocr` on the pages of blur 3, 4 and 5 from 6.2, 10.7 and 21.9% to 5.1, 8.0 and 16.9%, which is little, and there are no really blurred pages here to confirm it on. Four kinds of denoising were tried and none adopted: on pages with lines about 40 pixels high `pp-ocr` loses nothing up to noise 100 as it is; on the pages with small writing (reduced to 40%, noise 35 and 50: 6.8 and 9.1%) a 3 × 3 median filter gives 20.6 and 26.6%, a Gaussian blur of 0.8 gives 7.1 and 9.6%, non-local means of strength 20 gives 11.6 and 15.4%, and only non-local means of strength 10 and a bilateral filter are a little better (5.9 and 8.6%, 6.1 and 8.6%), by less than a point. Uneven light, down to a fifth in one corner, costs nothing either (5.6%).
- **Real pages**: none of the 152 pages and photos of the Traditional Chinese part of MDPBench sets off the correction of the levels or of small writing (lowest contrast 0.165, lowest line height 16 pixels); `apple-vision` reads the same text and the same line boxes as before, and so does `pp-ocr` but for the 18 pages that are turned. `pp-ocr` names no defect on any of them and `apple-vision` on 2 (one text cut off, one text too small). So the corrections of levels and of small writing and the limits have so far been checked on synthetic degradation only: there are no really faded, dark or small documents here to confirm them on.
- **What photographs lose is not one of the six defects**: a photograph against the scan of the same page, grouped by the conditions its file name states, has a median of +22.3 points for taken aslant (+5.8 once turned), +17.0 for the dark without a flashlight (4 photos, 2 of them also aslant; +10.9 once turned), +5.1 for wrinkles, +0.9 for shadow, +0.2 for creases, +0.2 for the reflection of a screen (10 photos) and −1.5 with the flashlight on (8 photos). So no measure of glare was added. The 9 photos labelled blurred have a measured `blur` of 0.02 at most and edges that are sharp to the eye; they have 5.8 points more errors than their scans (14.1 before pages were turned), but some of them are also aslant, in the dark or lying on their side, and how much of it is the blur cannot be told, so they cannot confirm the limits of blur. The 4 dark photos have a contrast of 0.17 to 0.22, far above the limit of `faint`, and no defect is named on them.
- **Time**: measuring the quality takes a median of 4 ms a page and 22 ms at most; checking whether the levels are to be spread takes 0.5 ms.

## Method

The 74 handwriting images are composed from a public [Traditional Chinese handwritten character set](https://github.com/AI-FREE-Team/Traditional-Chinese-Handwriting-Dataset) (CC BY-NC-SA 4.0, not included here) into lines, columns, forms and pages with known text. Photos are simulated with tilt, uneven light, blur, noise and JPEG compression. "Touching characters" overlap each other, the closest thing to joined-up writing in the set. The printed pages are synthetic documents and pages of a public government publication rendered to images, degraded the same way.

## What these numbers do not say

**They are not the accuracy on your documents**: composed characters have no joined strokes, synthetic layouts and sentences are simple, and the arbitration thresholds were chosen on images of this kind. Measure your own samples before relying on the output:

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

`labels.jsonl` has one image per line: `{"image": "page.png", "text": "the full ground truth"}`. A page has its levels spread out before it is read, as the service does.

The limits of the [image quality](#image-quality) were found on synthetic degradation. To see whether they hold for your documents, add `--quality`: it runs `pp-ocr` alone and lists how many pages were given each defect and the error rate of those pages, and for each measure its lowest, median and highest value on these pages beside its limits. It prints numbers only: no name of a file and nothing that was read.

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --quality
```
