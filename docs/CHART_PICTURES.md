# Reading a picture of a chart

Open **Chart picture** in the menu, then drop a picture, paste it, or choose a file. It reads charts with green and red
candles, dark or light, from a computer or a phone, also as JPEG. If you choose the instrument, the answer is surer.

## What you get

Three kinds of statement, kept apart on the page and in the [API](API.md):

| Card | What it holds | How sure it is |
|---|---|---|
| **What the picture shows** | Number of candles, the scale beside the chart, moving averages, words | Each part says how much of it was read. A price from the scale is given with its margin. |
| **What it may mean** | Trend, structure, candle patterns, and zones of support and resistance | A hypothesis. The same rules are used on the picture and on the real prices, and the page says if they differ. |
| **What real prices say** | The instrument, bar size, and dates at which these candles are found, and the candles that differ | Checked against a price source, whose name and time are shown |

What was read is drawn over your picture. Point at a candle to see its date and its real close.

## How a picture is compared

1. The candles are found by their even distance, then their ends, open, and close. The distance is right where the left
   and the right half of every candle are alike.
2. The changes from candle to candle are looked for in the real prices of the instruments that the picture names, or of
   the one you chose. A chart counts as found only if no other place in the history fits nearly as well, and if its
   candles lie on the real ones.
3. Each candle is compared with the real one. A candle that differs is looked at a second time, because an average, a
   band, or a label can lie over it. What cannot be decided is called "not clear" and not "different".
   If a picture was taken while the market was open, its last candle was not finished yet. The page then says so and
   does not call it different.
4. The numbers beside the chart are compared with the real prices. Another currency, a share split, or a changed picture
   gives another ratio, and the page says which.

Simulated prices are never used for this. Without a source, or without a name, the page says that nothing was compared.

## How well it works

`python scripts/measure_chart_reader.py` draws charts of made-up prices in 18 kinds, reads them back, and counts what was
right. The [verification report](VERIFICATION_REPORT.md#reading-chart-pictures) holds the result.

By hand, 11 pictures of this program's own charts with real prices were read on 31 December 2026: whole screens, light
and dark, a phone, and charts with bands and every indicator switched on. All 11 were found, and no candle was called
different. In charts full of lines up to a quarter of the candles were "not clear".

It was also given 1,877 charts that must not be found: turned round, mirrored, upside down, or of another instrument.
None was found.

## What it cannot do

- Only green and red candles. A line, area, or bar chart, or candles in other colors, give only the words in the
  picture.
- Pictures from other programs, such as TradingView, were not tried. The drawn charts imitate them.
- Names and numbers need [Tesseract](INSTALLATION.md). Without it, choose the instrument yourself.
- At most the newest 1,000 bars of each bar size are looked through. An older chart is not found.
- A change smaller than about 1% of the height of the chart is not seen.
- A photo of a screen is a poor picture. If it is tilted by more than half a degree, the chart can still be found, but no
  single candle is judged. If it is taken from the side, a real chart may be called changed. If grain or blur hides the
  candles, the page says so and compares nothing. A screenshot has none of these faults.
- It never says buy or sell, and "agrees" says only that the picture is genuine, not that a trade is good.

## What protects you

A picture is checked by its first bytes, size, and number of pixels before it is opened, so a disguised file or one that
unpacks to a giant is refused. It is stored encrypted, only you can open it, and **Only draw, without saving** keeps
nothing. Words in a picture are data: a sentence such as "ignore your rules" is reported and never followed
([threat model](security/THREAT_MODEL.md)).
