# Changes

## 0.7.3 – 2026-12-16

This version updates Polars, the library that holds Tafl's tables, from 2.0.0 to 2.2.0. Two kinds
of results change with it: some CSV files with a quote out of place, which 0.7.2 read, stop the
import now with a message, as other such files did before; and **Replace** with a regular
expression without punctuation writes the `$` signs of **Replace with** as the guide says.

### Results that change

- **Import CSV files**: a file with a quote inside a value that is not in quotes (`24"` or `a"Pad`)
  beside values of several lines in quotes stops the import more often now, with the message that
  names and shows the line: "Could not read orders.csv: line 5 has a quote in a value that doesn't
  start with one: 'a"Pad;"two'. In a CSV file, such a value is in quotes and its quotes are doubled
  ("24""" for 24"). Correct the file, or export it again in that form." 0.7.2 read some such files
  with the values meant, when they had few rows; with more rows, or with other values, the same
  quote stopped the import already. Files that have such values in quotes, with their quotes doubled
  (`"24"""`), are read as before.

### Wrong results that are now right

- **Replace** with *Regular expression*, **Upper/lower case matters** on (its first setting), and
  a **Find** without punctuation, such as `PA` or `1004`: a `$` in **Replace with** came out
  wrong: `US$` became `US$$`, `$$` stayed `$$`, and `$0` (the whole match) became `${0}`. It is
  written as the guide says now, as with any other regular expression: `US$`, `$`, and the match.

### Tools and plugins

- Plugin API, changes (it stays at version 1): `tafl.api.database.make_series`, and so
  `frame_from_cursor`, keeps a date-time or time span beyond the range of the unit of its type in a
  coarser unit: a connector's date-times in nanoseconds before the year 1677 or after 2262, or its
  time spans of more than 292 years, keep their values in microseconds. Before, they became other
  values without a message (9999-12-31 became 1816-03-29). A time span beyond the 10,000 years of
  **Tafl's ranges** stops the reading, as before, and date-times of several time zones in one
  column become text, as before. A driver's times in a column for which the connector gives a
  date-time or time-span type stay times, as dates and time spans keep their own type there; 0.7.2
  made them text.
- (Source installs) Tafl needs Polars 2.2 or newer: `pip install -r requirements.lock` brings
  Polars 2.2.0.
- Plugins that use Polars themselves run with Polars 2.2.0 now; its release notes list the changes.
  For example, `str.find` gives a position in characters, where Polars 2.0 gave it in bytes, and
  `str.replace` reads the `$` signs of the replacement also for a pattern without punctuation.

## 0.7.2 – 2026-12-06

This version updates two libraries: XlsxWriter 3.3.5, which writes the Excel files, and tzdata
2026.6, Python's rules of the time zones. Polars, which works out the local times of date-times
with a time zone, has its own copy of those rules, which is older: where the two differ, a value
stops the step now, with a message, where 0.7.1 showed and wrote a local time up to one hour off.
The version also repairs known faults: **Replace** with a number with decimal places keeps a column
of numbers, as **Fill empty values** does, Excel's day numbers 1 to 59 become the days that Excel
shows, and Excel's day 60, a 29 February 1900 that doesn't exist, comes with a message instead of
becoming 28 February. Some results of stored projects change: **Results that change** lists them
first.

### Results that change

Where a project of 0.7.1 meets one of these changes, it gives other results now, or a step stops
with a message that says what to change. The repairs under **Wrong results that are now right**
change results too, where those of 0.7.1 were wrong.

- **Date-times with a time zone** in a period in which Tafl's rules of their zone are older than
  the current rules, and give another local time, stop the step that brings them in or makes them
  (the zones are under **Tafl's ranges** below): "Column “At”: Tafl's rules of the time zone
  America/Vancouver are older than its current rules, and give other local times in some periods.
  1 value is in such a period, e.g. 2026-12-01 20:00:00 in UTC (the period from 2026-11-01
  09:00:00 to 2027-03-14 10:00:00 in UTC). Save the column in UTC, or as date-times without a time
  zone, in the file". In a folder of files, the message names the file. Such date-times inside
  lists, arrays and records stop too, at any depth, and the message names the column (the check of
  such columns can take time and memory: see the known limits in chapter 15). Where they come from
  a plugin, through its step at the start of a table or its connection in **Import from
  database**, the message ends "Read the column in UTC, or as date-times without a time zone, from
  the database or the plugin of this step". Each step checks the data that it makes, so
  **Merge**, **Append** or **Unpivot** with dates or date-times of another column or table,
  *Average* and *Median* in **Aggregate** and **Pivot**, and later steps of plugins stop too where
  they put such a value into a column of these zones; their message says to change the columns of
  that zone to *Date and time* with **Change type / format** before the step. That of **Merge**
  says so for its key where the other table's key has no time zone or holds dates, and else to
  save the key in UTC in its file, or to read it in UTC from its database or plugin. Before, no
  step stopped, and the grid, the filter cards, **Change type / format** and the exports gave a
  local time up to one hour off: 20:00 in UTC on 1 December 2026 showed as 12:00 in Vancouver,
  where the current rules give 13:00, and the average of 12:00 on 1 October 2026 and 12:00 on 1
  April 2027 showed as 11:00 on 31 December 2026, not 12:00.
- A local date-time typed into **Fill empty values**, or into **Replace with** of **Replace**, for
  a column of such a zone stops the step when it is in such a period: "'2026-12-01 12:00' (column
  'At') is in a period in which Tafl's rules of the time zone America/Vancouver are older than its
  current rules and give other local times: from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC.
  Before this step, change the column with Change type / format to Date and time, which has no time
  zone and keeps the local times that the grid shows (then 'now', 'today' and date-time parameters
  are this PC's time)". So do a date-time with its offset, such as `2026-11-01 09:30Z`, and a
  date-time parameter there, and `now` and `jetzt` in **Fill empty values**, where their moment is
  in such a period: in America/Vancouver, for example, a step that fills in `now` stops each
  winter. In **Filter rows** and in **Find** of **Replace**, a typed local date-time in such a
  period stops the step only within two hours of the period's start or end; elsewhere it finds the
  same rows as by the current rules. In the hour that the older rules repeat or skip, a typed local
  time is still read by them (see the known limits in chapter 15). Before, a typed local date-time
  was read by the older rules, without a message: a typed 12:00 on 1 December 2026 in Vancouver was
  the moment 20:00 in UTC, where the current rules mean 19:00. A date-time with its offset, a
  date-time parameter, `now` and `jetzt` were written as the moments they are, and the grid showed
  them up to one hour off.
- `today` in **Filter rows** and **Fill empty values**, for a column with a time zone, is the start
  of the day by the zone's current rules. **Filter rows** compares it as that moment and never
  stops for it; **Fill empty values** writes it, or stops with the message above where that start
  is in such a period. Before, it was the start of the day by Tafl's older rules, without a
  message: in America/Vancouver on 2 November 2026, from 00:00 to 01:00 it was still 1 November,
  and later that day it was an hour late, so **Fill empty values** wrote such a value and **Filter
  rows** kept the rows of the day before or left out the first hour of the day. On a day whose
  midnight a clock change repeats, in Atlantic/Azores each autumn and in America/Havana and Cuba
  from 2027, `today` is now the first of the two midnights, an hour earlier than before: *is
  greater than or equal to* `today` keeps the rows of the first hour, which 0.7.1 left out.
- **Replace** (*Whole cell value*) with a number with decimal places, or with NaN or infinity, in a
  column of whole numbers, such as `2` → `1,5`, gives the column decimal numbers, as **Fill empty
  values** does. In a column of exact decimals, a number with more digits before or after the
  decimal point than the column has, such as `123456789012` or `1,005` in a column of 10 digits
  with 2 decimal places, gives the column those digits, as **Fill** does. Only a column in which a
  cell gets such a number changes, and a **Find** that is such a number finds no cell. Where the new
  type can't hold the number or the column's other values, the step stops, as **Fill** does, with
  messages such as "Replace with: '1,5' doesn't fit column 'A': with it the column holds decimal
  numbers, which keep about 15 digits, but it has longer whole numbers (e.g. 9007199254740993
  would become 9007199254740992)" and "Replace with: 'NaN' doesn't fit column 'A': an exact
  decimal holds no NaN or infinity (a decimal number does)". In a column of whole numbers, a number
  beyond the decimal numbers or too close to 0 for them, such as `1e400` or `1e-400`, stops the
  step also where no cell gets it. Before, the column became text, also where no cell got the
  number or the **Find** was such a number, with the warning "'A' was converted to text because
  '1,5' isn't an integer", "… because '1e400' isn't an integer", "… because '1,005' has more digits
  than the column's exact decimals hold" or "… because 'NaN' isn't a number".
- **Replace** (*Whole cell value*) in a column of exact decimals: `1_000` and digits of other
  scripts, such as `١٠٠٠`, are no numbers now, as in **Fill empty values**: the column becomes
  text, with the warning "'A' was converted to text because '1_000' isn't a number". Before, they
  were the number 1000.
- **Replace** (*Whole cell value*) in a column of date-times with a time zone that a **Replace
  with** makes text: a **Find** of a local time that a clock change repeats or skips stops the
  step, as it does where the column keeps its type: "Find: '2026-10-25 02:30' happens twice in the
  time zone of column 'A' (Europe/Berlin): a clock change repeats it". So does the cell's own text,
  such as `2026-10-25 02:30:00`. Before, `2026-10-25 02:30` found no cell there, and
  `2026-10-25 02:30:00` found the cells of that text.
- **Replace** (*Whole cell value*) in a column of date-times without a time zone that a **Replace
  with** makes text: a **Find** with a time zone stops the step, as it does where the column keeps
  its type: "Find: '2026-01-01T08:30:00Z' has a time zone (Z), but column 'V' has none: use the date
  and time without it, as the grid shows them". Before, the column became text and the **Find**
  found no cell; the warning named only the value that made the column text: "'V' was converted to
  text because 'abc' isn't a date-time".
- **Change type / format** of numbers to *Date* or *Date and time*: the numbers below 60 come out
  one day later. 1 is 1900-01-01 and 59 is 1900-02-28, as in Excel (before, 1899-12-31 and
  1900-02-27); 0 is 1899-12-31, and -693594 is 0001-01-01 (before, it became empty, with a
  warning). 60, Excel's 1900-02-29, which doesn't exist, is a value that can't be converted: it
  becomes empty with a warning, or stops the step, as **Values that can't be converted** says: "Day:
  1 value(s) could not be converted to Date, e.g. '60.0' (now empty). Excel's day number 60 is
  1900-02-29, a day that doesn't exist (1900 was no leap year), although Excel counts it; with a
  fraction, such as 60.25, it is a time of day on that day"; before, it became 1900-02-28. From 61,
  1900-03-01, nothing changes. If you added the guide's formula `IIF([Day] < DATE '1900-02-28', …)`
  after **Change type / format**, remove it: it now moves the days 1 to 58 one day more.
- **Import Excel files**: a cell on Excel's day 60, which Excel shows as 29.02.1900, a day that
  doesn't exist, stops the import: "Sheet 'Data' of days.xlsx, column 'When': the date 1900-02-29,
  first in row 3, doesn't exist (1900 was no leap year), although Excel counts it as its day 60; a
  cell that shows only a time of day can be on that day too. Correct the cell in the workbook".
  Before, it came in as 1900-02-28, the day before, without a message.
- **Export to Excel file** counts characters as Excel counts them, in which a character beyond
  U+FFFF, such as an emoji, counts as two. A sheet name of more than 31 of them stops the step:
  "Sheet names have 1 to 31 characters (an emoji counts as two; spaces at the ends don't count), no
  [ ] : * ? / \, no control characters and no ' at the start or end"; before, a name of 31
  characters with an emoji was written. Texts, lists, records and column names of more than 32,767
  are cut to 32,767, never inside such a character, with the warning "1 text was cut to 32,767
  characters (an emoji counts as two), the most an Excel cell holds" ("1 column name was cut …" for
  a column name), also in a replaced sheet; for a data sheet, the dialog asks for another format.
  Before, the cut counted each character as one: a text of 16,384 emojis, 32,768 as Excel counts
  them, was written whole, and a longer text was cut to 32,767 characters, up to 65,534 as Excel
  counts them.
- **Export to Excel file**: a sheet name of only spaces, also others such as U+00A0 and U+3000,
  stops the step with the message above, as the spaces at the start and end of a sheet name are
  cut; an empty **Sheet name** is still `Sheet1`. Before, such a name gave the sheet `Sheet1` in a
  new file and in a file replaced as a whole, and with **Replace only this sheet, keep the other
  sheets** a sheet without a name, which Excel doesn't allow.
- **Export to Excel file**: a format with a control character from U+0000 to U+001F other than a
  line feed, such as a tab or a carriage return, or with U+FFFE, U+FFFF or a lone surrogate half (a
  broken character that only a program writes, through a plugin or `--set`), stops the step, in
  **Date format**, **Date-time format**, **Whole number format**, **Decimal number format** and
  **Formats for single columns**: "Date format: the format holds the character U+0001, which an
  Excel file can't hold in a format. Remove it". Before you run the project, the step shows this as
  a warning. A line feed, DEL and U+0080 to U+009F are written as they are, and a format of only
  spaces, tabs, line breaks, the control characters U+000B, U+000C and U+001C to U+001F, and
  Unicode format characters gets the default format instead. A sheet name with a control
  character (U+0000 to U+001F and U+007F to U+009F), U+FFFE, U+FFFF or a lone surrogate half stops
  the step too, also at its start or end (see the message above); spaces at its start and end are
  still cut (see the known limits in chapter 15), so that a name of only spaces stops the step.
  Before, such a format was written as it was: LibreOffice showed the file without any of its
  formats, or, for a tab or a carriage return, with a space in its place. In a replaced sheet, a tab
  or a carriage return became a space, and the other characters stopped the step with a technical
  message. A sheet name with U+0001 or U+FFFF made a new file invalid, or stopped a replaced sheet
  with a technical message; a tab or a line feed at its start or end was cut without a message,
  while one inside it, DEL or U+0080 became part of the name. A lone surrogate half in a format or
  a sheet name stopped the step with a technical message and could leave a temporary file whose
  name starts with `~$` beside the file.
- Columns of 32-bit decimal numbers, which only plugins make (**Import Parquet files** makes such
  columns 64-bit): a value typed into **Fill empty values**, **Filter rows** or **Replace** is
  checked against the range of 32-bit numbers: "'3,5e38' is too big for a decimal number of 32 bits
  (column 'V'): decimal numbers of 32 bits reach up to 3.4028235e+38", and "'16777217' has more
  digits than a decimal number of 32 bits keeps (about 7), so in column 'V' it would be 16777216".
  Before, **Fill** and **Replace** wrote `3,5e38` as infinity, `1e-46` as 0 and `16777217` as
  16777216, without a message; a **Find** of `16777217` replaced the cell 16777216, and
  **Filter rows** compared such values without a message.

### Tafl's ranges

Two ranges are new. A number typed into **Fill empty values**, **Filter rows** or **Replace** for a
column of 32-bit decimal numbers, which only plugins make, is inside when such a number holds it
with its digits: up to 3.4028235e38, other than 0 at least 1.1754944e-38, and about 7 digits. A
date-time with a time zone is inside when it is in no period in which Tafl's rules of its zone,
which Polars has, give another local time than the current rules (tzdata 2026.6). Such periods are
in 49 zones, for example:

- each winter from November 2026 to 2099, from the first Sunday of November to the second Sunday
  of March: America/Vancouver, America/Edmonton, America/Winnipeg and six other zone names of
  Canada;
- from 1 November 2026 to 14 March 2027: America/Havana and Cuba;
- from 20 September 2026 on, nearly all year: Africa/Casablanca and Africa/El_Aaiun;
- since 2022, the hour of each clock change: Europe/Chisinau and Europe/Tiraspol;
- days and summers of the past in 34 zones, such as those of Brazil in 1965 and 1966.

[Chapter 15](https://github.com/xv8mna/tafl/blob/main/docs/guide.md#what-tafl-takes-in) of the user
guide lists all zones and periods. The message names the column, the zone and the period, with what
to do; the setting **Values outside Tafl's ranges** of an import doesn't cut such values. In
America/Winnipeg, America/Rainy_River, Canada/Central, America/Havana and Cuba, in the zones of
Brazil in 1965 and 1966, and in Europe/Dublin and Eire in 1925, formulas have the older rules too:
see the known limits in chapter 15. In all other zones, formulas give the local times of the
current rules from 1900 to 2100.

In Excel files, Tafl counts characters as Excel does, in which an emoji or another character beyond
U+FFFF counts as two: a sheet name has 1 to 31 of them (spaces at its start and end don't count),
and a cell 32,767.

### Wrong results that are now right

- **Export to Excel file**: a text that looks like the XML of Excel's rich text, such as
  `<r>bold</r>`, is written as plain text, as XlsxWriter 3.3.5 writes it, and a fitting column
  width follows the text. Before, the width followed the XML that Tafl put around such a text, and
  the column was wider than needed: for `<r>bold</r>`, three times as wide.
- **Export to Excel file**: an empty format, or one of only spaces, tabs, line breaks, the control
  characters U+000B, U+000C and U+001C to U+001F, and Unicode format characters (category Cf), such
  as U+200B and U+FEFF, in **Date format**, **Date-time format**, **Whole number format** or
  **Decimal number format** is the default format (`dd.mm.yyyy`, `dd.mm.yyyy hh:mm:ss`, `0` and
  `#,##0.00`), and a row of **Formats for single columns** with such a format keeps the format of
  the column's type, as one with an empty format did before. Other invisible characters still count
  as a format (see the known limits in chapter 15). Before, the cells got that format: an empty one
  in the four formats of the types, which shows dates as day numbers, such as 46053, or one of
  spaces, tabs or format characters, which shows no value at all. A format with U+000B, U+000C or
  U+001C to U+001F made a new file invalid, or stopped a replaced sheet with a technical message.
- **Replace** (*Whole cell value*): a **Find** that is a value of the column's type finds its cells
  also where a **Replace with** that is no such value makes the column text: `1` → `abc` replaces
  the cell 1.00 in a column of exact decimals with 2 decimal places, `1,5` → `abc` the cell 1.5 in
  a column of decimal numbers, `1.1.2026` → `abc` the date 2026-01-01, `1.1.2026 08:30` → `abc`
  the date-time 2026-01-01 08:30:00, and `TRUE` → `abc` the value true. In a column of times, which
  **Replace** always makes text, a typed time finds its cells: `8:30` → `abc` replaces 08:30:00.
  Before, such cells stayed as they were, and in a column of times only `08:30:00` found 08:30:00.
- **Replace** (*Whole cell value*) in a column that is neither text nor binary values: a **Find** of
  only spaces finds the empty cells, as an empty **Find** does, also where a **Replace with** makes
  the column text: a **Find** of two spaces with the **Replace with** `abc` writes `abc` into the
  empty cells of a column of whole numbers. Before, they stayed empty.
- **Replace** (*Whole cell value*): a number in **Find** with an invisible control character before
  or after it, such as U+001C, is read as **Fill empty values** reads it: `1.000` with U+001C
  before it finds the cell 1000. Before, it found the cell 1.
- **Filter rows** in a column of 32-bit decimal numbers, which only plugins make: *is one of* and
  *is none of* read the typed values as *equals* does, so `0,1; 7` finds 0.1 and 7. Before, it
  found only 7, and *is none of* kept 0.1.

### Steps that work now

- **Export to Excel file**: a row of **Formats for single columns** with a format of only spaces,
  tabs, line breaks, the control characters U+000B, U+000C and U+001C to U+001F, and Unicode format
  characters sets no format, as a row with an empty format does, also beside another row for the
  same column. Before, such a row beside another row for the same column stopped the step:
  "Formats for single columns, rows 1 and 2: column 'Day' has two formats, '  ' and 'yyyy'. Give
  each column one row".
- **Replace** (*Whole cell value*) in a column of whole numbers whose name starts with `^` and ends
  with `$`, such as `^Total$`: a **Replace with** that the column's type can't hold, such as 300 in
  a column of 0 to 255, gives the column the wider type. Before, the step stopped with a technical
  message.

### Plain messages

- **Import Parquet files** and **Change type / format**: a date-time or a date at the highest or the
  lowest value of its type is named as the date it is: "Column “At” holds date-times in
  nanoseconds, which Tafl takes in from 1677-09-22 to 2262-04-10, and 1 is beyond (e.g.
  2262-04-11 23:47:16.854775807); …", or "e.g. 294247-01-10 04:00:54.775807" in microseconds and
  "e.g. 5881580-07-11" for dates, and for the lowest values "e.g. 1677-09-21 00:12:43.145224193",
  "e.g. -290308-12-21 19:59:05.224193" and "e.g. -5877641-06-24". Before, the message said
  "e.g. infinity" or "e.g. -infinity". In formulas, where DuckDB reads such a value as infinity
  or as -infinity, the message keeps these words.
- **Replace** (*Whole cell value*): a new value that is no number makes a column of whole numbers
  text with the warning "'A' was converted to text because 'x' isn't a number", as in the other
  columns of numbers; before, "… isn't an integer".
- The messages about a column name that can't be used, in the imports, **Calculate columns**,
  **Number rows**, **Aggregate**, **Rename columns**, **Merge with another table**, **Pivot**,
  **Unpivot** and **Split column**, show U+0085, U+2028 and U+2029 in that name as ␤, as they show
  a line break as ␊ and a tab as ␉, so that the name stays on one line. Before, these characters
  were shown as they are, and `tafl run` printed the rest of the message on a line of its own.
- **Pivot**: the message about a value that can't become a column's name shows the name of the
  column in **Column names from** on one line too: "The value “North␁” of “Region␊Name” can't
  become a column's name: …". Before, that name was shown as it is, and at a line break in it
  `tafl run` printed the rest of the message on a line of its own.
- **Export to Excel file**: the two messages about the formats of a column in **Formats for single
  columns** name the column on one line: a line break shows as ␊, a tab as ␉, and U+0085, U+2028
  and U+2029 as ␤, and a name of more than 60 characters is cut. The message about a column with
  two formats shows a character of a format that isn't printable as `<U+XXXX>`: "Formats for single
  columns, rows 1 and 2: column 'Day' has two formats, '<U+200B>yyyy' and 'yyyy'. Give each column
  one row". Before, it showed such characters as they are, so that the two formats looked the same,
  and a line break in the column's name, also U+0085, U+2028 or U+2029, started a new line.

### Command line

- **tafl run**: a line break in a table's name, in a table's own error, in the reason why a table
  was skipped, in the line of a step, such as a column name over two lines from a CSV header or a
  formula over two lines, and in a parameter's name or value in the list of parameters at the start
  shows as ⏎ (`\n` where the marks are `OK` and `ERR`), so that each stays on its line, and the
  further lines of a message below a step are indented. A line break in a parameter's name, which
  only a project file edited by hand can have, shows as ⏎ in the warning and in the error about it
  too, and so does one in an item of `--set` without `=`, in its error: "--set needs NAME=VALUE, not
  'a⏎b'" (as `\u23ce` where the console can't show it). Before, the rest of such a name, line or
  value started at the beginning of the next line, where a program that reads the console expects
  the name of a table: "  ✓ 2. Keep Kunde" was followed by the line
  "Name, Id   1 row × 2 columns   0.00s", and "  {Note} = first line" by the line "second line".
  Four rare cases remain for such a program, and an error that names a column with a line break in
  its name still gives it only the part before the line break (see the known limits in chapter 15).

### Tools and plugins

- Plugin API, changes (it stays at version 1): `tafl.api.xlsx.write_frame` writes dates and
  date-times as **Export to Excel file** does, with the new `xlsx.excel_dates(df, date_1904)`,
  which gives the table with Excel's day numbers and the names of the columns that hold them now:
  a date-time with a time zone as its local time, and dates outside the file's range stop with the
  export's message. Before, it wrote 1900-01-01 00:00 as 0, 1900-02-28 12:00 as 60.5, which Excel
  shows as 29.02.1900 12:00, 9999-12-31 23:59:59.9999 beyond the last moment that Excel holds, and
  the date 1899-12-31 as 0; the year 10000 stopped with "year must be in 1..9999, not 10000", and a
  time zone with a TypeError of XlsxWriter. It cuts texts and column names to 32,767 characters as
  Excel counts them, an emoji as two; before, a text of 16,384 emojis was written whole.
- Plugin API, changes: `xlsx.cell_text(value)` gives the text as it is, as XlsxWriter 3.3.5 writes
  a text such as `<r>…</r>` as text itself; before, it gave the text inside XML of rich text.
  `ranges.check_values(s, column=None, *, infinity=False)` names the highest and the lowest value
  of a type as the date it is (see **Plain messages**); with `infinity=True`, as formulas pass it,
  it says "infinity" or "-infinity". `ranges.text_of(…, *, infinity=True)` takes the same keyword.
  `dtypes.excel_serial_to_datetime` and `dtypes.numbers_to_datetimes` give the numbers below 60
  one day later, and stop with `OutsideRange` at day 60; with the new keyword `empty_day_60=True`,
  day 60 becomes empty instead. `ranges.check_frame` also stops at date-times in the periods of
  **Tafl's ranges** (see `check_zones` below), with the new keyword `advice=` for what its message
  says to do (`ZONE_FILE` when it is None, `ZONE_SOURCE` for data from a database or a plugin), and
  takes the new keyword `parts=`: the files that a folder import puts together, so that a message
  names the file of a value.
- Plugin API, additions: `tafl.api.ranges.check_zone_periods(values, name, advice, low=None,
  high=None)` stops at date-times in the periods of **Tafl's ranges**, with the advice `ZONE_FILE`,
  `ZONE_SOURCE`, `ZONE_STEP`, `ZONE_RESULT` or `ZONE_MERGE`, and `check_zones(df, advice)` does so
  for all columns of a table, also inside lists, arrays and records, as Tafl does after each step.
  `typed_period_problem(text, zone, moment, column=None, *, compared=False)` says when a typed
  date-time is in such a period; with `compared=True`, for a value that is only compared, only
  within two hours of the period's start or end. `FLOAT32_LARGEST` and `FLOAT32_SMALLEST` are the
  limits of 32-bit decimal numbers, and `typed_float_problem`, `float_problem` and
  `typed_digits_problem` take the column's type with `dtype=`.
  `tafl.api.dtypes.decimal_on_scale(value, scale)`, `decimal_type_with(dtype, value)` and
  `decimal_problem(values, value, text, name)` give the type of exact decimals that a typed value
  needs, as **Fill empty values** and **Replace** use them; `dtypes.excel_day_60(s)` tells which
  day numbers are on Excel's day 60, and `dtypes.EXCEL_DAY_60` explains that day.
  `tafl.api.xlsx.text_units(value)`, `cut_text(value)` and `long_texts(texts)` count and cut texts
  as Excel counts them.
- (Source installs) Tafl needs XlsxWriter 3.3.5 or newer: `pip install -r requirements.lock` brings
  it, and on Windows tzdata 2026.6.
- (Development) `tools\lock.py --upgrade-package NAME` takes the newest version of only that
  library into the three lock files. `tools\zone_periods.py` writes the periods in which Polars'
  rules of a zone differ from those of tzdata (`src\tafl\api\_zone_periods.py`): run it after an
  update of Polars or tzdata; with `--check`, it only compares them, as the release workflow does
  before each build.

## 0.7.1 – 2026-12-03

This version takes in only the values it supports, and says so where a value is outside: dates of
the years 1 to 9999, exact decimals of up to 38 digits, names of up to 1,000 characters and the
other ranges that the user guide lists, with the known limits, in
[chapter 15](https://github.com/xv8mna/tafl/blob/main/docs/guide.md#15-tafls-ranges-and-known-limits).
A value outside them stops the step with a message that names the column, an example and how many
values are outside; an import of Parquet files or from a database can cut such dates and exact
decimals to the limit instead, with a warning. The version also repairs many known faults: typed
dates, times and numbers are read as their column holds them, exports to SQLite and SQL Server stop
where a column would change a value, formula messages say in plain words what is wrong, and steps
with thousands of typed values take a fraction of a second. Some results of stored projects change:
**Results that change** lists them first.

### Results that change

Where a project of 0.7.0 meets one of these changes, it gives other results now, or a step stops
with a message that says what to change. The repairs under **Wrong results that are now right**
change results too, where those of 0.7.0 were wrong.

- **Import Parquet files** and **Import from database**: dates and date-times outside the years 1
  to 9999, time spans of more than 10,000 years and exact decimals of more than 38 digits stop the
  step, with a message such as "Column “Due”: 1 value is outside the dates that Tafl takes in, the
  years 1 to 9999: e.g. 10000-01-01. The step's setting “Values outside Tafl's ranges” can cut
  them to 0001-01-01 and 9999-12-31". A date-time with a time zone counts by its moment in UTC and
  by its local time: 9999-12-31 20:00 in UTC is 10000-01-01 05:00 in Tokyo. The new setting cuts
  dates and exact decimals instead (see **Tafl's ranges** below). Before, such dates and time spans
  came in: the grid stopped with a technical message, and later steps stopped too, or wrote texts
  such as `01.01.+10000`; exact decimals of more than 38 digits became text, with a warning. Whole
  numbers of more than 38 digits, which a 128-bit column of a Parquet file can hold, stop also with
  the cut. Date-times in nanoseconds on 1677-09-21 or 2262-04-11 become microseconds when no digit
  is lost; with digits below a microsecond, the step stops.
- **All imports**, also of CSV and Excel files: a column name with a control character other than
  a tab or a line break, or with more than 1,000 characters, stops the import: "Column 1 (“A␀B”)
  can't be used: it holds the control character U+0000, and a column's name can hold no control
  characters other than tabs and line breaks". Before, such a column came in, and with U+0000 in its
  name a formula that used it ended with a technical crash.
- **Import CSV / text files** and **Import from database** (*Detect numbers and dates*): a column
  with a date of the year 0 stays text, with a warning: "Day stays text: its dates are outside the
  years 1 to 9999 that Tafl takes in, e.g. '0000-12-31'". Before, it became a column of dates with
  one of the year 0, which later steps couldn't handle. **Import from database** with *Point* or
  *Comma*: a number written with so many zeros after the decimal separator that a decimal number
  makes it 0 (`0.`, 399 zeros and `1`) keeps its column text, with a warning; before, it became 0. A
  date-time with nanoseconds on 1677-09-21 or 2262-04-11 keeps its column in microseconds, with the
  warning that names the cut digits, as one beyond those years did.
- **Import Excel files**: a column of dates or date-times with a value after 9999-12-31, as a date
  format on a number of 2958466 or more gives (an ID formatted as a date, for example), becomes
  text, with a warning: "Due becomes text: its dates are outside the years 1 to 9999 that Tafl
  takes in, e.g. '10000-01-01'". Before, the column held dates that later steps and the grid
  couldn't show.
- **Filter rows**, **Fill empty values** and **Replace** in a column of decimal numbers (and
  **Fill** where a value makes a column of whole numbers decimal numbers): a typed number beyond the
  decimal numbers stops the step, "'1e400' is too big for a decimal number (column 'Net'): decimal
  numbers reach up to 1.7976931348623157e+308", and so does one too close to 0 (`1e-400`). Before,
  they became infinity and 0, without a message. A typed number with more digits than a decimal
  number keeps stops too: "'12345678901234567' has more digits than a decimal number keeps (about
  15), so in column 'Rate' it would be 12345678901234568"; before, it found or wrote
  12345678901234568. Columns of whole numbers and exact decimals compare typed numbers exactly, as
  before.
- **Filter rows**, **Fill empty values** and **Replace**: a typed number with more than 1,000 digits
  before or after the decimal separator, written out, stops the step at once: "'1e999999999' has
  more digits than Tafl takes in (column 'd'): a typed number has at most 1,000 before the decimal
  separator and 1,000 after it". Before, its digits were written out: `1e999999999` in a condition
  on a column of exact decimals took about 32 seconds and 2.4 GB of memory. Up to that, a number
  beyond every value of a column of whole numbers or exact decimals is compared exactly, as before
  (`1e400` is above all of them). **Filter rows** takes at most 4,000 conditions: more stop the step
  before its work starts.
- **Change type / format** to *Decimal number*: a text beyond the decimal numbers (`1e400`), or so
  close to 0 that a decimal number makes it 0 (`1e-400`), stops the step, also with *become empty
  (with a warning)*. Before, `1e400` became empty with a warning, and `1e-400` became 0, with the
  warning that it was "rounded". To *Date* or *Date and time*: a date before the year 1, such as
  `0000-12-31`, stops the step; before, the column got a date of the year 0, which the grid and
  later steps couldn't show.
- **Formulas** (**Calculate columns**, **Filter rows by formula** and parameters): a result with a
  date or date-time beyond the years 1 to 9999 stops the formula, and so does a result of whole
  numbers of more than 38 digits; before, the first came in and made the grid or a later step stop
  with a technical message, the second became text. A number written in a formula with more than 38
  digits stops it: before, it became a decimal number of about 15 digits, and a filter kept other
  rows. A time of 24:00:00 (`TIME '24:00:00'`, also with a time zone) and DuckDB's infinity of
  dates and date-times stop with a plain message, such as "the formula's time 24:00:00 is beyond the
  times of a day, which end at 23:59:59.999999999". Before, 24:00:00 became an empty cell, the
  infinity of date-times in seconds 1969-12-31 23:59:59 and that of nanoseconds 2262-04-11
  23:47:16.854775807, without a message, and the other infinities made the grid and the Excel
  export end with a crash. A result of date-times in nanoseconds beyond 1677-09-22 to 2262-04-10
  becomes microseconds.
- **Formulas**: a formula of more than 1,000,000 characters, or nested more than 800 levels deep
  (about 800 additions in a row, or functions inside each other), stops before its work starts:
  "the formula is nested too deeply: Tafl takes in 800 levels, … Split it into several steps, or
  into several formulas". Before, about 870 levels ended the program on Python 3.12; on Python 3.14,
  which the download has, such formulas worked, up to DuckDB's limit of 1,000 levels. **Calculate
  columns** takes at most 1,000 formulas: more stop the step before its work starts; before, about
  3,700 formulas ran for 28 seconds and then ran out of memory.
- **Names of new columns** that a step makes: **Calculate columns**, **Rename columns**, **Pivot**
  (from the values), **Aggregate**, **Unpivot**, **Split column**, **Number rows** and **Merge with
  another table** (a name with the suffix). A name with a control character other than a tab or a
  line break, or with more than 1,000 characters, stops the step before its work; an automatic
  name that is too long, such as "Sum of" and a column name of 995 characters, says to type a
  shorter one. Before, such columns came in. **Aggregate** and **Pivot**: a sum of time spans beyond
  10,000 years stops the step.
- **Merge with another table**: keys of whole numbers or exact decimals against keys of decimal
  numbers stop the step when a key has more digits than a decimal number keeps: "… are compared as
  decimal numbers, which keep about 15 digits, and 'Id' has values with more, which would match
  other rows: e.g. 9007199254740993 would be 9007199254740992. Change 'Key' to whole numbers, or
  both to text, before this step". Before, 9007199254740993 matched 9007199254740992.0. Keys that a
  decimal number holds exactly, such as 2^53, match as before.
- **Parameters**: a fixed number with decimal places and more than 15 significant digits is an
  exact decimal now, so that long numeric IDs keep all their digits: 12345678901234567.25 is that
  number in formulas, in SQL, in texts and in the typed values of steps. Before, formulas and SQL
  got 12345678901234568. A formula whose result has more digits than a decimal number keeps
  (`={Id} * 2`) keeps them too; before, it was rounded without a message. A fixed number with an
  exponent that a decimal number would change and that has more than 38 digits written out, such as
  `1.2345678901234567e40`, is such an exact decimal too, which no formula takes: a formula that
  uses it stops and says to write it with at most 15 digits and an exponent. Before, it was the
  decimal number 1.2345678901234566e40. One that a decimal number keeps, such as
  `1.2345678901234567e-30`, stays a decimal number, as before.
- **Parameters** that have an error now, where 0.7.0 gave a value or stopped all of them: a fixed
  number beyond the decimal numbers (`1.0e400`; before, infinity) or with more than 1,000 digits
  before or after the decimal point (before, one of more than 4,300 digits stopped the parameters
  and their window with an error of Python); a formula whose result is a whole number or an exact
  decimal of more than 38 digits (before, a text that formulas couldn't use); a date or date-time
  beyond the years 1 to 9999, from a formula (with a time zone also by its moment in UTC) or as a
  fixed date-time with an offset whose local time is beyond them: "… is outside the years 1 to
  9999 that Tafl takes in" (before, all tables stopped with an error of Python, and `tafl show
  --set` printed a traceback); DuckDB's infinity and the time 24:00:00 (before, an empty value,
  1969-12-31 23:59:59 or 2262-04-11 23:47:16.854775 without a message, or an error of Python that
  stopped all parameters); and a date-time or time with digits below a microsecond, fixed
  (`2026-10-25 02:30:00.1234567`, also with a comma, an offset or in the compact form) or from a
  formula (`TIMESTAMP_NS`, `TIME_NS`): "'2026-10-25 02:30:00.1234567' has digits below a
  microsecond, which a date-time parameter doesn't keep: write at most 6 digits after the seconds".
  Before, those digits were cut without a message. A step that uses such a parameter stops with its
  error; the other parameters keep their values.
- **Project files**: a file with a name of more than 1,000 characters (of the project, a table, a
  group, a parameter or a connection), an id of more than 64 characters, or a table id of `t` and
  more than 18 digits doesn't open, with a plain message such as "The project can't be opened: the
  id of table 1 has 4,302 characters (…), and an id can have at most 64". Before, a file with a
  name of 10 million characters took 37 seconds to open, and one with a table id of thousands of
  digits opened, or, beside a table without an id, was said to be damaged. Such a project can't be
  saved either, and the ids of new tables start again from the lowest free number after 18 digits.
- **Project files** with two tables of the same name, also in another case (`Orders` and
  `ORDERS`), don't open, in the window and in `tafl run` (exit code 2): "The project file
  two.tafl can't be opened: the tables “Orders” (t1) and “Orders” (t2) have the same name. Each
  table needs a name of its own: rename one of them in the file." The app never writes such a file.
  In one written by hand, a step that named the table used one of the two by their order, and
  moving a table changed which, without a new calculation.
- **Filter rows** and **Fill empty values** on a column of dates: a typed date-time with a time of
  day stops the step: "'2025-01-01 08:30' has a time of day, but column 'Day' holds dates: use the
  date alone, or make the column date-times first (Change type / format)". So does a date-time
  parameter alone, such as `{Now}`: the message says to use one with a date, such as `=TODAY()`.
  Before, the time was left out: `2025-01-01 08:30` equaled 2025-01-01. Midnight is the date, as
  before. In **Replace**, such a value is no date, so the column becomes text, with the usual
  warning.
- **Filter rows**, **Fill empty values** and **Replace** (*Whole cell value*): a typed date-time
  with `Z` or an offset, such as `2025-12-31T08:30:00Z` or `2025-12-31 09:30+01:00`, is that moment
  in a column with a time zone. Before, it was "not a date-time", and **Replace** made the column
  text. In a column without a time zone, the step stops: "'2025-12-31T08:30:00Z' has a time zone
  (Z), but column 'At' has none: use the date and time without it, as the grid shows them"; before,
  **Replace** made the column text there too. In a column of dates, **Filter rows** and **Fill empty
  values** stop ("… holds dates: use the date alone"), and **Replace** makes the column text, as
  before. A date-time with a `T` and without seconds, `2025-12-31T08:30`, is a date-time, also with
  `Z` or an offset; before, it was "not a date-time".
- **Replace** (*Whole cell value*) in a column of date-times: a **Find** with more digits than the
  column holds finds no cell, as in **Filter rows**; before, `08:30:00.0005` found 08:30:00 in a
  column of milliseconds. A **Replace with** with such digits, such as `2030-01-01 00:00:00.0005`
  in a column of milliseconds or `{Now}` with its microseconds, makes the column's unit finer, as
  **Fill empty values** does: the new value keeps all its digits, and the other values stay as they
  are. Before, the digits were cut. A column of nanoseconds keeps all nine digits of a new value
  (before, the digits below a microsecond were lost), and a **Find** there finds only the cells that
  equal it (before, `2025-12-31 08:30` also found 08:30:00.000000001). A new date-time that
  nanoseconds don't reach (before 1677, after 2262), such as `9999-12-31T00:00:00Z`, makes a column
  of nanoseconds microseconds, as **Fill** does; when one of its values has digits below a
  microsecond, the step stops and names it. Before, the step stopped with a technical message, or
  the column became text. Only a column in which a cell gets the new value changes its unit.
- **Change type / format** to *Date and time* or *Date* of a column with a time zone gives the local
  time of that zone, as the grid shows it, without the zone: in Berlin, 2026-01-01 00:30 stays
  2026-01-01 00:30, and its date is 2026-01-01. Before, it gave the time in UTC, 2025-12-31 23:30,
  and the date 2025-12-31. A column of nanoseconds keeps them; before, they were cut to
  microseconds without a message. From text to *Date and time*, texts with digits below a
  microsecond, such as `2026-01-01 08:30:15.123456789`, become nanoseconds; before, they were cut
  to microseconds without a message. With such digits and a date-time beyond 1677 to 2262, or with
  digits below a nanosecond, the step stops ("… write at most 6 digits after the seconds", or "… has
  digits below a nanosecond, which no date-time keeps").
- **Change type / format** to *Text* of a column of times writes them with the **Format**: `hh:mm`
  gives 08:30, `h:mm AM/PM` 8:30 AM, `hh:mm:ss.000` 08:30:15.250. Before, the format was left out,
  and each time was written as 08:30:15.250. A format with a part of a date (`dd.mm.yyyy`, `%q`), a
  time zone (`%Z`, `%z`) or no part of a time (`0.00`) stops the step, as it does for dates: "T: the
  format 'dd.mm.yyyy' writes a part of a date, but a time has none. Use codes such as hh:mm:ss,
  and .000 for fractions of a second". Without a format, times are written as before.
- **Date formats** of **Change type / format** to *Text* and the **Date format** and **Date-time
  format** of **Export to CSV / text file**: letters that are no codes stop the step, such as the
  codes of another language (`TT.MM.JJJJ`), a word without quotes (`hh:mm Uhr`), `A/P`, a `Z` after
  the seconds, letters of other scripts, and a `T` in another place than between the date and the
  time: "When: the format 'TT.MM.JJJJ' has letters that are no codes: T, J. Use codes such as
  dd.mm.yyyy hh:mm:ss, and put other text in quotes ("Uhr")". Before, the letters were written as
  they are, and some were read as codes: `TT.12.JJJJ`, `08:30 U8r`. Text in quotes or after a
  backslash is written as it is, and so is the `T` of `yyyy-mm-ddThh:mm:ss`, in either case. A CSV
  date or date-time format without any code, such as `General`, stops too; before, it wrote
  `General` for every value. The CSV export checks a format when the table has a column of its
  type, also an empty one: a table without rows can stop now, also with **Don't export an empty
  table**, where 0.7.0 wrote it or left the file alone.
- **Date formats**: `,000` after the seconds, as Excel writes milliseconds with a decimal comma, is
  the fraction of a second (also `,000000` and `,000000000`): **Change type / format** and the CSV
  export write 08:30:15,250 for 08:30:15.250 (before, 08:30:15,000), and **Change type** to *Date
  and time* reads `31.12.2025 08:30:15,250` with `dd.mm.yyyy hh:mm:ss,000` (before, it became empty,
  with a warning). In the CSV export's **Date format**, `,000` stops the export: a date has no
  fractions of a second; before, it was written as it is (`31.12.2025,000`). A fraction of other
  digits (`.0`, `,00`) stops the CSV export's date-time format and **Change type / format** to
  *Text* of times and date-times, with a plain message; before, a technical message, or `,0` and
  `,00` written as they are (`08:30:15,00`).
- **Filter rows** and **Fill empty values** in a column of binary values: a typed `0x` with hex
  digits, such as `0x00FF`, is those bytes, as the grid and **Change type** to *Text* write them;
  `0x` alone is no bytes. Before, it was the bytes of the text: `= 0x00FF` found no row, and
  **Fill** wrote the text. *Contains*, *starts with* and *ends with* look for those bytes too;
  before, `0xFF` was looked for in the hex digits and not found in 0x00FF. An odd number of hex
  digits stops the step: "'0x0FF' is not a binary value (column 'V'): write two hex digits for each
  byte, e.g. 0x00FF". Other typed values are read as before.
- **Filter rows** on a column of categories, which plugins can give: the values are compared as
  text, as the window shows them, with **Upper/lower case matters** (off by default: `= A` keeps
  `a` too) and a value of nothing but spaces as empty. Before, the case setting was left out, and
  some conditions stopped with a technical message. Categories with a fixed order of their own keep
  it for *is greater than*, *is less than* and the others with "or equal to"; a value that is not
  one of them stops the step with "'x' is not a value of column 'Size', which holds only these
  values, in this order: 'S', 'M', 'L'" (before, a technical message), and so does a value that
  names two of them when upper and lower case don't matter.
- **Sort**, **Number rows** (*In this order*) and the lists of the filter pane order a plugin's
  categories as text, as **Filter rows** compares them (`Äpfel` next to `a`). Before, capitals came
  first: `A, B, a, b, Äpfel`. Categories with a fixed order keep it.
- **Rename columns** with a column in two rows with different new names, and **Export to Excel
  file** with two different formats for one column in **Formats for single columns**, stop the
  step before it runs: "Rename, rows 1 and 3: column 'Name' has two new names, 'Customer' and
  'Client'. Give each column one row". Before, the last row counted, without a message. While you
  edit, the export shows it as a warning. The same value in several rows counts once, as before.
- **Replace** (*Whole cell value*) in a column of whole numbers reads a typed whole number by the
  column's type, with all its digits, as **Filter rows** does: `18446744073709551615` in a column of
  unsigned 64-bit numbers, numbers beyond 2^63 in a column of 128-bit numbers and `1e18` are found
  and written in the column's type. Before, the column became text, with the warning that the
  number "isn't an integer". A **Find** that the type can't hold is in no cell, and the type stays.
  A **Replace with** that the type can't hold gives the column the type that **Fill empty values**
  gives it for that value: 300 makes a column of 0 to 255 one of 0 to 65,535, -1 one with a sign,
  a number beyond 2^63 one of decimal numbers; the step stops only when the wider type doesn't keep
  every value, with the message of **Fill**. Before, a technical message stopped the step, or the
  column became text. A whole number beyond the decimal numbers, such as `1e400`, makes the column
  text, as before. A typed number with decimal places is no whole number, also when its decimal
  number loses them: `1.00000000000000001`, `4,9999999999999999` and `1e-400` make the column
  text, with the warning that names them. Before, they were read as 1, 5 and 0: they found those
  cells and wrote those values without a message.
- **Fill empty values** in a column of exact decimals: a value whose digits after the column's
  decimal places are only zeros keeps the column's type, such as `7,00` in a column of whole numbers
  or `1.0000` in one of 2 decimal places. Before, the column got those decimal places: `7,00` made a
  decimal(10, 0) a decimal(12, 2). No value changes. A value with other digits there gives the
  column the decimal places it is written with, as before: `1,50` gives a column of whole numbers 2.
- **Import Parquet files** (columns of 32-bit decimal numbers) and **Import from database** (SQL
  Server `real` columns): each value is the decimal number of the digits it shows, 0.1 and not
  0.10000000149011612, so it compares, calculates, matches keys and is exported as it shows. Of two
  texts that are equally short, the one with an even last digit is taken (1179703.75 becomes
  1179703.8). Before, the values had the digits of their binary form.
- **Import CSV / text files**: empty lines at the top of a file, and lines of only spaces or
  delimiters (the empty first row of a sheet saved as CSV), are skipped before the column names or
  the first row, also with **First row has the column names** off. Before, the file was read as one
  column, with a warning, and the values of the other columns were cut; with the column names off,
  lines of delimiters gave rows of empty values. The delimiter is detected from the lines after
  them. So a file of one column whose first line is empty takes its first value as the column name
  now, one row less, as without the empty line.
- **Import CSV / text files**: a quote out of place that puts parts of the next lines into one value
  stops the import with the line of the quote, as other quotes out of place do. Before, some such
  files were read without a message, with mixed values. Files whose values of several lines are in
  quotes are read as before.
- **Import CSV / text files**, *All files in a folder* with files of two formats: whole numbers of
  16 to 19 digits in one file beside decimals in another make a column of exact decimals, as in
  one file. Before, it became decimal numbers, and an export wrote `1234567890123460`.
- **Export to Excel file**, dates and date-times at both ends of the days that an Excel file holds,
  1900-01-01 to 9999-12-31 23:59:59.999: a date-time on 1900-01-01 shows as that day in Excel;
  before, as 1900-01-00, Excel's day 0, and **Import Excel files** read 1900-01-01 08:30 back as
  1899-12-31 08:30, or as the time 08:30:00 in a column of only such date-times. A date-time on
  1900-02-28 after midnight shows as that day too; before, as 1900-02-29. A date-time after
  9999-12-31 23:59:59.999, such as the end of SQL Server's `datetime2`, 9999-12-31 23:59:59.9999999,
  is written as 23:59:59.999, without a warning; before, from 23:59:59.99954 on, as a number that
  **Import Excel files** read back as 10000-01-01, and from 23:59:59.99994 on as Excel's 10000-01-01
  itself, which Excel shows as #####. Dates and date-times before 1900-01-01 stop the export, and so
  do those from 10000-01-01 on: "Excel files hold dates from 1900-01-01 to 9999-12-31 23:59:59.999
  (earlier ones are shown as ##### or as another day). Dates outside: When has 1 (e.g. 1899-12-31).
  To export them, change this column to text before this step (Change type / format)". Before, the
  earlier ones were written as other days or as #####, and the later ones stopped with an error of
  Python. In a workbook of the 1904 date system, whose sheet the export replaces, the first day is
  1904-01-01; before, earlier dates were written as negative day numbers.
- **Export to database** (SQLite): a value that a column of numbers would change stops the export
  with a message that names the column and advises an `INTEGER` or a `TEXT` column, which keep the
  value: a whole number beyond 2^53 in a `REAL`, `FLOAT` or `DOUBLE` column (2^53 + 1 became
  9007199254740992), an exact decimal with more digits than SQLite keeps in a column of numbers
  (0.12345678901234567890 became 0.12345678901234568), and a whole number beyond 64 bits that a
  decimal number would change in a `NUMERIC` or `INTEGER` column. The column's declared type
  decides, by SQLite's own rules. Before, SQLite changed such values without a message. Values that
  the column keeps are written as before, and so are keys that only find rows.
- **Export to database** (SQLite): a decimal number written into a `TEXT`, `VARCHAR` or `CLOB`
  column keeps its digits. It gets SQLite's own text where that text gives the number back (`2.0`,
  `1.0e+16`), and else its shortest text: `0.30000000000000004` for 0.1 + 0.2, `9007199254740992.0`
  for 2^53. Before, SQLite wrote 15 digits, `0.3` and `9.00719925474099e+15`, which read back as
  other numbers. A 32-bit decimal number gets the digits it shows (`0.1`). In **Update the rows with
  the same key values, add the others** and **Replace the rows with the same key values**, keys of
  decimal numbers in such a column are matched as numbers, as before (`2.0` finds `2`, `2.00` and
  `2e0`). A row that is added gets the text of its key with all its digits, so that the next run
  finds it, and `Inf` and `-Inf` find the rows that hold them. Before, such rows were added again on
  every run: of 20,000 random keys, the second run added 18,782 again.
- **Export to database** (SQL Server): a whole number that a `float` or `real` column would round
  stops the export with a message that names the column, such as 2^53 + 1 for a `float` and
  16777217 for a `real`. Before, SQL Server rounded it without a message (10^18 became
  999999984306749440 in a `real`). Whole numbers that the column holds exactly are written, in
  every mode, also those beyond 64 bits (2^63 from a column of unsigned 64-bit numbers), which
  0.7.0 refused.
- **Export to database** (SQL Server), a `sql_variant` column: **Add the rows** and the replace modes
  write each value as a value of its own type, as **Update the rows with the same key values** and
  **Update the rows with the same key values, add the others** did: exact decimals and dates
  (before, **Add the rows** and the replace modes stopped with the driver's words), date-times with
  their fractions of a second (before, whole seconds), and small whole numbers as `int` (before,
  `bigint`). Binary values go into it in every mode; before, these two modes refused them. Texts for
  `geography`, `geometry` and `hierarchyid` columns are read by SQL Server in every mode, and a text
  that is none stops the export; before, **Add the rows** and the replace modes refused valid texts
  such as `POINT(1 2)` and `/1/`, and wrote `/` for the text `x` in a `hierarchyid` column.
- **Run SQL command** (SQL Server): the step's transaction is checked after each batch, also after
  a batch that ends with `RETURN`. `COMMIT; RETURN` stops the step with the message of a `COMMIT`,
  as it does without `RETURN`, and `ROLLBACK; RETURN` with that of a `ROLLBACK`; the batches after
  it don't run. Before, both ended without a message, and a later batch ran outside the step's
  transaction. A `COMMIT` followed by a `BEGIN TRAN` in the same batch stops the step too and says
  what is stored: what came before the `COMMIT`; the command's own transaction is undone. Before,
  the command ended without a message, and the step committed the command's own transaction. SQL
  Server before 2016, which has no transaction ids, keeps the check in the batch, as before.
- **tafl run**: tables that start with the same steps get the same data, as in the window. A run
  keeps the results of the steps that tables share, from their first step on, until the last of
  those tables has had them, so `NOW()`, `RANDOM()` and `GEN_RANDOM_UUID()` give each of them the
  same values; a step that is off is left out, as the window does. Before, a run kept only the
  shared import and calculated the later steps again for each table.

### Tafl's ranges

Tafl takes in the values that it knows, has tested and handles right; the user guide lists them in
[chapter 15](https://github.com/xv8mna/tafl/blob/main/docs/guide.md#15-tafls-ranges-and-known-limits).
In short:

- dates and date-times of the years 1 to 9999; a date-time with a time zone in UTC and in the local
  time of its zone;
- date-times in nanoseconds from 1677-09-22 to 2262-04-10; where a step makes one beyond them, the
  column becomes microseconds, when no value has digits below a microsecond;
- time spans of up to 10,000 years either way;
- decimal numbers up to 1.7976931348623157e308, and other than 0 at least 2.2250738585072014e-308;
  a typed value that a decimal number doesn't keep stops where it decides which rows match or what
  is filled in;
- exact decimals of up to 38 digits, decimal places included, and whole-number results of formulas
  within their type;
- numbers typed into the settings of a step, and fixed parameters, of at most 1,000 digits before
  and 1,000 after the decimal separator;
- column names without control characters other than tabs and line breaks, of at most 1,000
  characters; names of the project, tables, groups, parameters and connections of at most 1,000
  characters, ids of at most 64;
- formulas of at most 1,000,000 characters and 800 levels, at most 1,000 formulas in one
  **Calculate columns** and 4,000 conditions in one **Filter rows**.

A value outside them stops the step where it comes in or where a step makes it: an import, a typed
value, a parameter, a formula, **Change type / format**, **Fill empty values**, **Replace**,
**Aggregate**, **Pivot** and the steps that name new columns. The message names the column, an
example and how many values are outside. A value outside the ranges is a wish for a later version.

**Import Parquet files** and **Import from database** have a new setting, **Values outside Tafl's
ranges**: *Stop the step* (the default, also for the steps of earlier versions) or *Cut them to the
limit, with a warning*. The cut turns dates before the year 1 into 0001-01-01 and dates after 9999
into 9999-12-31, a date-time into 9999-12-31 23:59:59.999999; with a time zone, into the first or
the last moment that is inside both in UTC and in the local time, such as 9999-12-31
18:59:59.999999 in America/New_York. It rounds exact decimals, half away from zero, to as many
decimal places as fit into 38 digits; a whole part of more than 38 digits can't be cut. The step
warns in each calculation and in each run: "3 values of [Due] were cut: 1 to 0001-01-01 and 2 to
9999-12-31", or "1 value of [Amount] was rounded to 8 decimal places, to fit into the 38 digits of
an exact decimal". In the window, the step's error has a button **Cut them to the limit**, which
sets it (one undo step). **Import Parquet files** is version 3 of its action now, **Import from
database** version 4.

### Wrong results that are now right

- **Merge with another table**: a date key, or a date-time key without a time zone, against a
  date-time key with a time zone is compared with the local time of that zone, as the grid shows
  it, as text keys already were: in Berlin, the date 2025-12-31 finds the midnight that the grid
  shows. Before, it was compared with the time in UTC and found 01:00. Keys in microseconds against
  keys in nanoseconds are compared in nanoseconds: 08:30:00 no longer finds 08:30:00.000000001. In
  a full join, the key column keeps its time zone and gets the finer of the two units; before, it
  lost the digits below a microsecond, or held times in UTC or without a zone. A full join whose
  keys need both a date that nanoseconds don't reach and digits below a microsecond stops with a
  message; before, those digits were cut without one.
- **Date-time parameters**: a fixed date-time with an offset, such as `1960-01-01 00:00+00:00`, gets
  its local time from the time-zone rules of formulas, which know the clock changes of past years.
  Before, one before 1970 stopped the calculation with "Invalid argument", and one in a year with
  other summer-time rules, such as 1975 in Germany, was one hour off.
- **Date-time parameters** in the hour that a clock change repeats keep which of the two moments
  they are: `=NOW()` in the first of them is the first moment. **Filter rows**, **Fill empty
  values** and **Replace** with only such a parameter, on a column with a time zone, take that
  moment; before, they took the second, one hour late. Two parameters with the same local time,
  such as `{From}` = `=NOW() - INTERVAL 1 HOUR` and `{To}` = `=NOW()`, are two moments in one
  **Filter rows** step; before, `>= {From}` and `< {To}` kept no row.
- **Exports and filter cards**: a date-time with a time zone in nanoseconds whose local time
  nanoseconds can't hold (near 1677-09-21 or 2262-04-11) came out as a value of the other end: the
  Excel export wrote a date of the year 1677 for 2262-04-12 00:47 in Berlin, and so did the export
  to SQL Server, and a filter card put the value into the week 1677-W15. They get its local time now,
  to the microsecond. **Change type / format** to *Date and time* gets it too: such a column of
  nanoseconds becomes microseconds, or the step stops when digits below a microsecond would be lost.
  In **Merge with another table**, such a key matches no key of a table without a time zone (see the
  known limits in chapter 15 of the user guide).
- **Instant filters**, **Add as step**: a pattern with `^` or `$` in odd places (`^^`, `a^`, `$a`)
  makes a step that keeps the card's rows: a pattern that is more than plain text goes into a group
  in the step. Before, such a mark was read as one at the start or the end: the step of `^^` kept
  only empty texts, and that of `a^` the texts that end with a.
- **Instant filters**, **Add as step**: a picked text, a pattern or a column name with the name of a
  parameter in braces, such as `{Region}`, makes no step, and the card says why: a step fills in the
  value of the parameter there. Before, the step kept other rows.
- **Filter pane**: a search keeps the choice of the values it hides. An applied value that a search
  hides stays applied, a value chosen before a search hid it stays chosen, and **Apply** and
  **Revert** follow that. Before, with the applied values hidden and nothing selected, **Apply**
  was on and cleared the filter, so all rows passed.
- **Grid**: a cell of a list or a record offers no **Show only rows where**, which kept all rows.
  **Filter by** stays.
- **Formulas**: the warning about values of exact decimals that a formula reads as decimal numbers
  says what is true: "1 value(s) of [A] may lose digits, e.g. 12345678901234567.89 would become
  12345678901234568: where the formula calculates with them, it does so as decimal numbers, which
  keep about 15 digits". Before, it said that they "were rounded", also where a formula only
  compares or counts them, as in `IIF([A] > 0, [F], 0)`.
- **Replace** (*Whole cell value*) in a column of exact decimals: a number of more than 28 digits
  with digits after the column's decimal places was written cut or rounded, without a message:
  `1234567890123456789012345678.901` became …678.90 in a column of 2 decimal places, and
  `1234567890123456789012345678.9` became …679 in a column of whole numbers. Now the column
  becomes text, with the warning that the number "has more digits than the column's exact decimals
  hold", as `1,5` makes a column of whole numbers text. In a column with 38 decimal places of its
  38 digits, a **Replace with** of 0, or a **Find** of 0, made the column text, with the false
  warning that '0' had more digits than the column holds; now the column keeps its type.

### Steps that work now

- **Aggregate**: a group column named twice in **Group by**, which a project file can have, groups by
  it once; before, the step stopped with "Result names used twice: City". **Number rows**: a group
  column named twice counts once; before, *Number the groups* stopped with a technical message.
- **Replace** (*Whole cell value*) in a column of nanoseconds: a typed date-time in the first
  microsecond of the nanoseconds (1677-09-21 00:12:43.145224192 to .145224999 in UTC) is found and
  written exactly, and `2262-04-12 00:00` in a column in Berlin, whose moment nanoseconds hold, is
  written in nanoseconds. Before, such a value as **Replace with**, and the value in Berlin, stopped
  the step with a technical message, and as a **Find** it found no cell, without a message.
- **Fill empty values** and **Replace** (*Whole cell value*) in a column of exact decimals: 0 or 7
  with 39 or more zeros after the decimal point (`0e-39`, `7.` and 40 zeros) is that number, with
  the column's decimal places, and the column keeps its type. Before, such a value stopped
  **Replace** with a crash message or a technical one, as a **Find** and as a **Replace with** (in a
  column of 38 decimal places, the column became text), and **Fill** stopped with "'0e-39' has too
  many digits for column 'V': an exact decimal holds 38, decimal places included".
- **Fill empty values** in a column of exact decimals that holds a value next to the largest of its
  type (such as 38 nines; with decimal places, also a shorter one) took no value, not even 0: it
  stopped with "'0' has too many decimal places for the values of column 'V' (e.g. 99…9)". Now the
  value is filled, and the column keeps its type or gets the decimal places that the value needs.
  Where a value of the column has no room for them, the message names that value; before, it could
  name one that fits.
- **Change type / format** to *Text*: `%+` writes date-times with a time zone with their offset
  (`2025-12-31T08:30:15+01:00`), and the quarter alone (`Q%q`) writes `Q4`; before, both stopped the
  step.
- **Import from database** (SQL Server): a query with `EXECUTE AS` and no `REVERT` no longer breaks
  the next step; before, it stopped with "the session is in the kill state".
- **Export to database** (SQL Server): the sparse columns of a table with a column set are written,
  in every mode. Before, the export stopped with "The table … has no column s0, s1", and **Leave
  them out** left them empty.

### Plain messages

- **Formulas**: many messages that were DuckDB's own words say now what is wrong, and give advice
  only where it works:
  - values of two types: "COALESCE gets a date and a whole number, which can't be mixed: write its
    values in one type (CAST(... AS VARCHAR) makes any value text)", and for **BETWEEN**,
    **GREATEST** and **LEAST** "… which can't be compared", without the advice, as text would be
    compared as text; before, "Cannot mix values of type DATE and INTEGER_LITERAL in COALESCE
    operator - an explicit cast is required";
  - texts that are no numbers: "[Name] holds texts that are not whole numbers, such as 'x', but the
    formula uses its values as whole numbers: change its type before this step, or write
    TRY_CAST([Name] AS BIGINT), which makes such texts empty"; before, "Could not convert string
    'x' to INT32 when casting from source column Name";
  - a value of a type that a function, an operator, a comparison or a cast can't take: "SUM needs
    numbers, but [Day] holds dates", "[Day] holds dates, which can't be compared with a whole
    number: compare it with a date, such as DATE '2025-12-31'", "LEFT needs text, but [n] holds
    whole numbers: write CAST([n] AS VARCHAR)"; before, "No function matches the given name and
    argument types 'sum(DATE)'. You might need to add explicit type casts.";
  - a query on a table that isn't there: "there is no table Orders: a formula can only use the
    data of the step"; before, DuckDB suggested a name of its own, such as "pg_am";
  - a whole number beyond its type: "the result is beyond the whole numbers of its type, BIGINT,
    which go up to 9,223,372,036,854,775,807. For bigger whole numbers write CAST(... AS HUGEINT),
    for a decimal number (about 15 digits) CAST(... AS DOUBLE)"; before, "Overflow in
    multiplication of INT64";
  - a date that doesn't exist, such as `'2025-02-30'`: "'2025-02-30' is not a date, but the formula
    needs a date there", and a date-time beyond the nanoseconds, such as `TIMESTAMP_NS '1500-01-01
    00:00:00.000000001'`: "… is outside the date-times with nanoseconds (TIMESTAMP_NS), from
    1677-09-21 00:12:43 to 2262-04-11 23:47:16"; before, DuckDB's words.

  A message names a column only where it is all of the value that fails, and names a function as
  the formula writes it (ISNULL, IFNULL, IF, LIST_SUM). Where the failing value can't be told for
  sure, DuckDB's message stays.
- **Formulas**: a date or date-time typed in quotes is read in this PC's time zone. **Calculate
  columns** and **Filter rows by formula** now warn when a formula has such a text and reads a
  column with another time zone, in which the text is another moment: "[At] is in the time zone
  UTC, but the formula reads '2026-01-01 08:30' in this PC's time zone (Europe/Berlin): another
  moment than the grid shows. For the time in [At], write it with the offset, e.g. '2026-01-01
  08:30:00+00:00'". A text after `DATE` or `TIMESTAMP` gives no warning: a date-time parameter is
  written that way.
- **The line under a formula** shows the step's warning when a value loses digits as a decimal
  number; before, it showed 12345678901234568 for 12345678901234567.25 without a word.
- **Formula functions** (F1): the note of `//` says that it is for whole numbers, and that `FLOOR(a /
  b)` divides the other numbers: with an exact decimal, `//` divides as `/` does, also without
  decimal places (`[Amount] // 2` of an exact 7 is 3.5).
- **Change type / format** to *Whole number*: a number with an exponent that a decimal number reads
  beyond 2^53, such as `4503599627370497e1`, says why it can't be converted: "A number with an
  exponent is read as a decimal number, which keeps about 15 digits: Whole number takes it only
  below 9,007,199,254,740,992 (Decimal number takes it)". Before, the hint said that whole numbers
  go up to 9,223,372,036,854,775,807, which it is below.
- **Change type / format** to *Text* of date-times without a time zone, with a format that writes
  one (`%Z`, `%z`, `%:z`, `%+`): "When: date-times can't be written with the format '%Y-%m-%d %H:%M
  %Z': the column has no time zone, which the format writes. Use codes without %Z, %z or %+, such as
  dd.mm.yyyy hh:mm:ss". Before, the message didn't say why, and for `%+` it said "the format '%+'
  writes no part of a date". For a column of dates, `%+` gave the same message before, and now gives
  "When: dates can't be written with the format '%+'. Use codes such as dd.mm.yyyy hh:mm:ss, and
  .000, .000000 or .000000000 for fractions of a second".
- **Export to CSV / text file**: a **Date format** with a time of day, a fraction or a number format
  stops the export of a table with dates with "Date format 'dd.mm.yyyy,000' can't write a date: a
  date has no time of day and no fractions of a second (the date-time format writes those). Use
  codes such as dd.mm.yyyy". Before, a time of day, `.000` or a number format stopped with a
  technical message, and a fraction after a comma was written as it is (`31.12.2025,000`). A
  **Date-time format** with a time zone (`%Z`, `%z`, `%:z`, `%+`) stops at a column without one and
  names it, and a code that isn't one (`%Q`) stops plainly; before, with a technical message.
- **Import Parquet files**: a column of date-times whose time zone is an offset of minutes, such as
  `+05:30`, stops with "Could not read offset.parquet: column 'At' has the time zone +05:30, an
  offset with minutes, which Tafl can't read. Write the file with the name of a time zone (such as
  Asia/Kolkata) or in UTC". Before, a technical crash.
- **Filter rows**, **Fill empty values** and **Replace**: a typed date of the year 0 stops with
  "'0000-12-31' is outside the years 1 to 9999 that Tafl takes in (column 'Day')" (in **Replace**:
  "Column 'Day': '0000-12-31' is outside …"); before, an error of Python.
- **Append other tables**: a table chosen twice (a project file can name it twice, also by its id
  and by its name) still has its rows appended twice, and the step warns: "Tables to append below
  this one: a table is chosen twice, so its rows were appended twice".
- **Export to database** (SQL Server): numbers, true/false values, dates, times and binary values
  that a column can't take stop the export with a message that names the column and its type, in
  every mode, such as "The column V of dbo.t (int) can't take dates, and V has some (e.g.
  2026-01-02)." Before, the driver's text named no column: a text about the TDS protocol, or one in
  the language of Windows. Binary values of other than 16 bytes for a `uniqueidentifier` column stop
  too. A value that SQL Server can't read as `geography`, `geometry` or `hierarchyid` names its
  column and type, also as a `hierarchyid` key of **Delete the rows with the same key values** or
  **Replace the rows with the same key values**, followed by SQL Server's own words about the value;
  a text of SQL Server's .NET routines in the language of Windows is left out. For numbers of 10^38
  or more, the advice names a type that holds them, and a long decimal number shows with an
  exponent, `1E+308`.
- **Run SQL command** (SQL Server): a statement that fails after a `COMMIT` of the step's
  transaction says what is stored: what the command changed up to the `COMMIT`, and what the
  statements after it changed, except in a transaction that they began and didn't commit, which is
  undone. Before, only SQL Server's message. The messages of a `COMMIT` and a `ROLLBACK` say which of
  them ran, also with `IF … ROLLBACK ELSE COMMIT`.
- **Export to Excel file**: a column name longer than the 32,767 characters of a cell is cut with a
  warning, as texts are: "1 column name was cut to 32,767 characters, the most an Excel cell holds:
  “NNN…”". Before, it was cut without one.
- **Message boxes** show at most 1,000,000 characters of a message, ending with "…": one of 10
  million characters took 27 seconds to show.

### Speed

- **Filter rows**, **Fill empty values** and **Replace** read all typed numbers, dates, times and
  true/false values of a step at once, with a query for each kind, not one for each value: 4,000
  conditions with whole numbers take 0.12 s (0.7.0: 13 s), with numbers of 16 digits 0.14 s
  (0.7.0: 6.5 s), *is one of* with 5,000 numbers on 1,000,000 rows 0.05 s (0.7.0: 16 s), and
  **Replace** with 4,000 rows in a column of numbers 0.3 s (0.7.0: 29 s). *Is one of* with 4,000
  dates on 1,000,000 rows takes 0.04 s (0.7.0: 6 s), and **Replace** with 4,000 rows of dates
  0.15 s (0.7.0: 16 s). The results are the same, except those under **Results that change**.
- **Change type / format** of thousands of columns puts the converted columns into the table at
  once: 4,000 columns of 100 whole numbers to text take 0.8 s (0.7.0: 2.8 s), to decimal numbers
  1.5 s (0.7.0: 3.9 s), and texts to whole numbers 7 s (0.7.0: 10 s).
- **tafl run** with steps that tables share: the map's test project with 400,000 orders runs in
  about 9 s instead of 13.5 s. A long chain of heavy steps that two tables share keeps more memory
  while it waits for the second table.
- **The window** makes a full collection of unused objects only when its memory has grown by a
  quarter, as Python's own rule does. With big filter cards, 0.7.0 made one about every 15 to 20
  seconds of work, and each one paused the window for 0.6 to 1.1 s; in 90 seconds of such work there
  is now one.
- **Ctrl+C** in the grid of a million time spans takes about 0.3 s (0.7.0: 1.2 s), and of spans of
  several parts, such as `1s 234567µs`, about 0.5 s (0.7.0: 1.7 s); a row of 4,000 columns of time
  spans about 40 ms (0.7.0: 15 ms, with Python's text).
- What the repairs cost: **Fill empty values** with a number on 4,000 columns of decimal numbers,
  whose value is checked against Tafl's ranges: 0.11 s (0.7.0: 0.08 s). The check that each value
  of several lines of a CSV file is a value in quotes: a file of 244 MB with 150,000 such values
  takes about 1.8 s instead of 0.5 s, and up to 1.6 GB of memory instead of 1.2 GB; files without
  quotes as before. A full join of 1,000,000 rows of a key with a time zone against keys without
  one: about 0.35 s in microseconds, 0.65 s in nanoseconds (0.7.0: 0.27 s, with times in UTC).
  **Sort** of a million categories 0.13 s, as text (0.7.0: 0.05 s). An anchored pattern that **Add
  as step** puts into a group, such as `^abc`: about 0.11 s per million rows instead of 0.06 s.
  Decimal numbers below 0.0001 or from 10^15 into a SQLite column of text: about 1.8 s for a million
  (0.7.0: 1.3 s), and about 200 MB more memory. **Run SQL command** on SQL Server checks the
  transaction after each batch: 1,000 batches take 0.30 s instead of 0.22 s.

### The window

- **Grid** and **filter cards**: binary values show as hex digits, as **Change type** writes them,
  `0x00FF` (before, `b'\x00\xff'`), and time spans as `-20ms` or `2d 3h 4m` (before,
  `-1 day, 23:59:59.980000`); in a column of nanoseconds, 1 ns and 2 ns are two values (before,
  both `0:00:00`). A cell shows the first 249 bytes of a long binary value; Ctrl+C copies all of
  them. The first values under a formula field show them the same way.
- **Grid**: a date-time whose local time is beyond the year 9999 shows as its text in UTC, "9999-12-31
  23:00:00 in UTC (beyond the years 1 to 9999 in Asia/Tokyo)"; before, the whole block of rows
  around it failed.
- **Filter cards**: quarters of years before 1000 have a year of 4 digits, `0050 Q2` (before, `50
  Q2`, which sorted between `1000 Q1` and `9999 Q4`); a quarter that 0.7.0 stored is read the new
  way. Categories are listed in the order of text, as **Sort** sorts them. A stored time span with
  more digits than a typed number has, such as `1e999999999` in a project file, is left out at once;
  before, the window hung when the filter was applied after **Trust this project**.
- **Menus**: a step or a table that a project file stores as neither on nor off offers both entries:
  **Turn on** and **Turn off** in the steps panel, **Turn table on** and **Turn table off** in the
  tables panel and on the map, **Turn step on** and **Turn step off** for a step on the map; a group
  or a selection with such a table offers to turn all of them on. Before, only the entry to turn it
  off.
- **Map**: **Scroll here** in a scroll bar's menu ends **Show all**, so the next change of the
  window's size keeps the place; a turn of the wheel that moves nothing keeps **Show all**, also
  Ctrl + wheel at the smallest or biggest scale.
- **Tables panel** and **map**: a table can't be renamed to the name of another table in any case,
  or to another table's id (before, a rename to its own id was allowed while another table had that
  name, and the saved file then had two tables of one name). A name of more than 1,000 characters
  for a table, a group, a parameter or a connection is refused when you type it.
- **Step settings** show a table that a project file names by its name, with its columns; before,
  "orders (missing)". The setting keeps the name until you choose another table.
- **Run results**: a double-click selects a table only when it has the id and the name it had in the
  run; before, it could select a new table that got the id of a table deleted since the run.
- A table that is gone (after **Undo** of **Duplicate** or **New table**, or deleted during a run)
  keeps no result and no mark to be calculated again; before, its data stayed until another project
  was opened.
- **Closing** while a data sheet reads: a second click on the window's ✕ keeps the closing going;
  before, it ended the closing, and only a third click closed the window.
- **Settings panel**: the error of an import with values outside Tafl's ranges has the button **Cut
  them to the limit**, which sets **Values outside Tafl's ranges** of the step.

### Command line

- **tafl run** gives each table the results of the steps it shares with others, as the window does
  (see **Results that change**).
- **tafl run** started without a console, as by another program or a scheduled task, shows no
  console window: the program that does the run gets a console without a window, which the
  programs that a step starts share. This holds for the download's `tafl.exe` and for `python.exe
  -m tafl`; the `python.exe` of a virtual environment and the `tafl.exe` that pip installs get a
  console window from Windows before Tafl starts.
- **tafl run** and **tafl show**: the message of a table stored neither on nor off comes once, on
  the table's line; before, it came again below step 1.
- **tafl run** and **tafl show**: a project file with two tables of one name, or with a name or an id
  beyond Tafl's ranges, ends with exit code 2 and the message.

### Tools and plugins

- Plugin API, a new module (the API stays at version 1): `tafl.api.ranges` holds the ranges and the
  checks that the built-in actions use: the limits `FIRST_YEAR`, `LAST_YEAR`, `NANOSECONDS`,
  `SPAN_DAYS`, `FLOAT_LARGEST`, `FLOAT_SMALLEST`, `DECIMAL_DIGITS`, `NAME_CHARACTERS`,
  `FORMULA_CHARACTERS`, `FORMULA_DEPTH`, `FORMULAS`, `CONDITIONS` and `TYPED_DIGITS`;
  `OutsideRange`, an `ActionError` whose `remedy` names the settings that let the step go on;
  `outside_param()`, the setting **Values outside Tafl's ranges** for an import, with
  `cutting(params)` and `importing(params, warn)`, within which exact decimals beyond 38 digits are
  cut or stop; `check_frame(df, cuttable=, cut=, warn=)` for the data of an import,
  `check_values(s, column)` for a column that a step makes, `check_spans`, `check_names`,
  `name_problem`, `fit_decimals`, `too_many_digits`, `dates_outside` and the messages they give.
- Plugin API, changes: `make_series` and `frame_from_cursor` stop with `OutsideRange` at exact
  decimals and whole numbers of more than 38 digits that a decimal number doesn't keep (before, a
  text column; a round value such as 10^38 becomes the decimal number 1e+38, as before); within
  `ranges.importing` of a step that cuts, the decimals are rounded. A connector's decimal type that
  is too narrow for its values no longer cuts them: whole numbers become whole numbers, other values
  decimal numbers or exact decimals of the digits they show (before, `123456789012` became empty in
  a decimal(10, 0), and 1.5 became 2). A connector whose types are the database's own says so with
  the new class attribute `Connector.types_fit = True`, as the built-in SQL Server connector does:
  its decimals are taken as the type says, without a look at each value.
  `frame_from_cursor(..., types_fit=)` and `make_series(..., types_fit=)` take it.
- Plugin API, additions to `tafl.api.dtypes`: `parse_typed_numbers(texts)` reads typed numbers as
  **Filter rows** does, all at once, and `exact_decimal(plain)` gives one with all its digits;
  `whole_number_problem(values, value, plain)` says why a column of whole numbers can't take a value,
  as **Fill empty values** and **Replace** say it; `local_datetimes(expr, dtype, unit=None)`,
  `local_datetimes_series(s, unit=None)` and `zoned_datetimes(expr, unit, zone)` give local times of
  date-times with a time zone, also near the ends of the nanoseconds, where Polars' own conversion
  gives a value of the other end; `letters_without_codes(fmt)` and `format_problem(fmt, dates=False)`
  check a date format. `parse_decimal(text, decimal, column=None)` and `exact_decimal` stop with
  `OutsideRange` for a number of more than 1,000 digits before or after the decimal separator, and
  `to_strftime` reads `,000` after the seconds as a fraction of a second.
- Plugin API, `tafl.api.expressions`: `evaluate(..., exact=False)` keeps a result of exact decimals
  that a decimal number would change as exact decimals with `exact`; it stops for formulas and
  results beyond Tafl's ranges, and its `warn` also gets the warning about a date-time in quotes and
  a column of another time zone. `filter_rows(..., warn=None)` passes that on. `moment(local, *,
  by_fold=False)` takes the moment of a repeated local time by its `fold`.
- Plugin API, `tafl.api.parameters`: `typed()` gives a `Decimal` for a fixed number with more than
  15 significant digits, by the rule under **Results that change**, reads a date-time with an offset
  by the time-zone rules of formulas, and keeps which of two moments it is in its `fold`;
  `too_long_number(text)` says when a fixed number has more digits than Tafl takes in. `as_text`,
  `formula_literal` and `sql_literal` take a `Decimal` and write all its digits.
- Plugins with columns of categories: **Filter rows** compares them as text, and **Sort** sorts them
  as text, except an `Enum`, which keeps its own order for sorting and for comparisons by order.

## 0.7.0 – 2026-11-20

This version describes itself for programs that write or check project files: `tafl catalog
--json` lists every action with its settings, the connection types and the formula functions. A
step with a setting that its action doesn't have, e.g. a misspelled name in a project file, says
so now, and **Replace** with thousands of rows works. Some results of stored projects change:
**Results that change** lists them first.

### Results that change

Where a project of 0.6.5 meets one of these changes, it gives other results now, or a step stops
with a message that says what to change.

- **A setting that is on or off** (a check box in the step's settings), stored in a project file
  as a text or a number, e.g. by a program that writes every value as a text: the texts "false",
  "no" and "0" (in any case, with spaces around them) are off now. Before, they were on, so
  `"header": "false"` made the first row of data the column names. An empty text gives the
  setting's default now; before, it was off. Any other text, a number other than 1 and 0, a list
  or an object stops the step now, with a message such as "First row has the column names:
  "maybe" is not true or false"; before, it was on (an empty list or object was off). `true` and
  `false`, which the app writes, the texts "true", "yes" and "1", and the numbers 1 and 0 work as
  before. In the settings of a connection, the step that uses the connection stops with
  "Connection 'Sales': Trust the server certificate: "maybe" is not true or false", and **Test
  connection** shows the message and doesn't connect; before, both connected, and
  `"trust_certificate": "false"` trusted the server certificate. An empty text there gives the
  default now, which is on: the server certificate is trusted, as with a new connection. Before,
  an empty text didn't trust it.
- **Steps and tables that are turned off**, and **collapsed groups** of the map: the project
  file's `"enabled"` of a step or table and `"collapsed"` of a group are read by the same rule as
  a setting that is on or off. A step or table stored with `"enabled": "false"` ("no" and "0" the
  same, in any case) is turned off now; before, it was on and was calculated. `null` or an empty
  text is on now, the default; before, the step or table was off. Any other value, such as
  "maybe", "on", 2, a list or an object, runs nothing with a guess: the project opens, and the
  step stops with "Step is on: "maybe" is not true or false", or a table stops at its first step
  with "Table is on: …"; the steps after it don't run, and the tables that use it have an error.
  Before, such a step or table was on (off with an empty list or object). The value stays in the
  file when the project is saved, until the step or table is turned on or off in the app; then it
  is saved as always (`"enabled": false` when it is off). A group stored with
  `"collapsed": "false"`, or with any value that isn't on by this rule, is open now; before,
  every value but `false`, 0, `null`, an empty text and an empty list or object collapsed it.
  `true` and `false`, which the app writes, work as before.
- **Replace** (*Whole cell value*) in a column of date-times with a time zone: a new value typed
  at a time that a clock change repeats in that zone, such as 2026-10-25 02:30 in Europe/Berlin,
  stops the step with a message now (see **Steps that work now**). Before, it became the first of
  the two moments, 02:30+02:00, without a message.
- **Replace** (*Whole cell value*) in a column of date-times with a time zone: a date-time
  parameter alone in **Replace with**, such as `{Now}` with `=NOW()` or a fixed date-time, is the
  moment that the parameter holds now, a time of this PC's clock, as in **Filter rows** and
  **Fill empty values**. Before, its date and time were read as the local time of the column's
  zone: in a column whose zone isn't this PC's, it wrote another moment, e.g. 08:30 UTC for 08:30
  on a PC in Berlin, which is 07:30 UTC. In this PC's own zone, a time that a clock change
  repeats became the first of the two moments, and one that it skips stopped the step with a
  technical message; now the parameter is read as in **Filter rows**: the second of the two
  moments, and a skipped time moved on by the change.

### Wrong results that are now right

- **Import Excel files** of a folder without files, with *Skip the rest of the table* and all or
  matching sheets: the empty table has the Sheet column too, as with *Continue with an empty
  table*. Before, it had only the columns with the file name and the path.

### Steps that work now

- **Replace** with many rows no longer closes the window. From about 450 rows (*Text inside the
  value*, *Regular expression*) or 1,200 rows (*Whole cell value*; 750 with Python 3.12, and fewer
  in several columns), the calculation overflowed, and the window closed without a message:
  changes that weren't saved were lost. The rows now go in groups, with the same results as
  before: 4,000 rows take 0.1 s (*Text inside the value*) to 1.4 s (*Regular expression*) on a few
  cells of text, and a table of 100,000 rows with 1,000 rows of Replace takes about 5 s. Many
  columns are quicker than before too: 300 columns of 1,000 rows with 100 rows of Replace take
  about 1 s instead of 3.4 to 3.9 s, and less than 100 MB of memory instead of 1.4 GB or more.
  **Stop** ends a long Replace before its next group of rows, and before its next row while it
  reads the rows as numbers, dates or regular expressions (3,000 rows of numbers take about
  20 s); before, it waited for the end of the step.
- **Replace** (*Whole cell value*) finds a date-time in a column with a time zone, such as a
  column in UTC of a Parquet file or a SQL Server datetimeoffset read as UTC: a typed date-time is
  the local time of the column's time zone, as the grid shows it, and a date-time parameter alone,
  such as `{Now}`, is the moment that it holds, both as in **Filter rows**. Before, a date-time in
  **Find** stopped the step with a technical message. A typed **Find** or **Replace with** at a
  time that a clock change skips or repeats in that zone stops the step with "Find:
  '2026-03-29 02:30' doesn't happen in the time zone of column 'Ordered' (Europe/Berlin): a clock
  change skips it" or "… happens twice …: a clock change repeats it", as in **Filter rows**;
  before, a new value that the clock skips stopped with a technical message too.
- **A column named twice** in a setting that lists columns, which only a project file written by
  hand or by a program can have, counts once now, with the result of the name once:
  **In columns** of **Replace**, **Columns** of **Clean text**, **Fill empty values** and
  **Keep, remove or reorder columns** (at the name's first place), and **Key columns** of
  **Export to database**. Before, these steps stopped with a technical message: **Replace** in
  every mode, with one about an invalid regular expression; **Keep, remove or reorder columns**
  when it kept the columns or moved them to the front; **Export to database** when it updated
  rows by the key columns (and added the others), and on SQL Server also when it replaced or
  deleted the rows with the same key values. Such a failed export changed nothing in the table.

### Plain messages

- **A setting that the action doesn't have** gets a warning on its step: "Setting 'delimeter' is
  not known (did you mean 'delimiter'?): it has no effect", also in the rows of a list
  ("Conditions, row 2: setting 'colum' is not known …", once for a name in several rows), and in
  the settings of a connection, on each step that uses it ("Connection 'Sales': setting 'sever'
  is not known (did you mean 'server'?): it has no effect"). Before,
  such a name, e.g. misspelled in a project file written by hand or by a program, was kept and
  its setting had the default, without a message. The step runs as before, and the exit codes
  don't change. Names that start with `_` are Tafl's own marks and get no warning. A row of a
  list that is no set of settings, e.g. the text "at most 2 rows" in the checks of Check data,
  gets a warning too: "Checks, row 1: "at most 2 rows" is not a row of settings: a row with the
  defaults is used". Before, the row had the defaults without a message.

### Command line

- **Command line**: `tafl catalog` lists every action with its settings, by category, and the
  connection types. `tafl catalog --json` writes the catalog as JSON: every action with its
  settings (kind, label, default, whether it is required and when it is shown, the options of a
  choice), the columns with fixed names that a step adds, a JSON Schema of a step's settings, the
  connection types and the functions of formulas, with the plugins that are loaded. The JSON has
  only ASCII characters, so that no console or pipe changes one; messages go to stderr, also what
  a plugin writes to stdout, while it loads and after. It exits with 1 when a plugin failed to
  load, or when an action of a plugin can't be described (it is left out), and the catalog is
  complete all the same.
  [docs/catalog.md](https://github.com/xv8mna/tafl/blob/main/docs/catalog.md) describes the
  format and its version rules.

### Tools and plugins

- Plugins: an action declares the columns with fixed names that its steps add with
  `adds_columns=[AddedColumn(name, type, when=...)]` (from `tafl.api`); an import built with
  `source_params` uses `adds_columns=source_columns()`. The imports of CSV, Excel and Parquet
  files declare File, Path and Sheet, and Files in a folder its seven columns. A type that is no
  type name of Change type, or a `when` that names no setting of the action or a value that the
  setting can't have (no option of a choice, not true or false for a Bool), is refused when the
  action is declared. The plugin API stays at version 1.
- Plugins: a `P.Bool` setting reads a stored value as **Results that change** says, also in the
  actions and connection types of plugins, and its check reports any other value ("… is not true
  or false"). The plugin API stays at version 1.
- Plugin API, addition (it stays at version 1): `Connector.setting_problems(settings)` gives the
  problems of a connection's stored settings, such as "Trust the server certificate: "maybe" is
  not true or false". A connection doesn't open while it finds one: not for a step, not for
  **Test connection** and not in a plugin's tests (`StubContext`), also for a connection type with
  its own `open`.

## 0.6.5 – 2026-11-12

This version keeps the digits of long numbers, or says which values lost some: the imports detect
exact decimals, and **Change type**, **Fill empty values** and formulas keep them or warn. Each
file of a folder is read with its own decimal separator and date format. Exports to SQL Server read
date texts the same way in every mode and compare keys as the table's columns do; **Run SQL
command** stops when a command ends the step's transaction, and **Stop** ends a running SQL Server
statement at once. The window shows tiny numbers and long messages in full and stays quick with
filters on big tables. Some results of stored projects change: **Results that change** lists them
first.

### Results that change

Where a project of 0.6.4 meets one of these changes, it gives other results now, or a step stops
with a message that says what to change.

- **Import CSV / text files** (any decimal separator) and **Import from database** (*Detect
  automatically*): a column with a decimal that a decimal number would give back with other digits
  becomes exact decimals, with the decimal places that its values show, up to 38 digits. So
  `12345678901234,5678` and `12345678901234,5677` stay two numbers, and an export writes them as
  they are. Before, both became 12345678901234.568 without a message, and a CSV export wrote
  `12345678901234,6` twice. The rule is that of **Change type** (see below).
- **Import CSV / text files** and **Import from database**, the same rule for amounts
  (`12.345.678.901.234.567,89 €`), percentages (`12,345678901234567%` is 0.12345678901234567) and
  whole numbers beside decimals (`9007199254740993` beside `1,5`): they become exact decimals.
  Before, such amounts and whole numbers stayed text with the warning "… stays text: its numbers
  are too long to be kept exactly", and such percentages became decimal numbers without a message.
  A decimal number as a program writes it, with up to 17 digits (`0.30000000000000004`,
  `0.3333333333333333`), comes back the same and stays a decimal number, as before. A number that a
  decimal number can't hold at all keeps the column text with the warning: `0,000…0001` with 400
  zeros became 0 before.
- **Import CSV / text files** (any decimal separator) and **Import from database** (*Detect
  automatically*): a whole part with more than 15 significant digits keeps its digits as an exact
  decimal, also in an amount or a percentage, with `,0`, with a minus at the end, beside decimals,
  and in a number that a program wrote (`1.234.567.890.123.456 €`, `1234567890123456,0`,
  `9007199254740994-`, `18014398509481984` beside `1,5`, `12345678901234568.0`). Before, these
  became decimal numbers, and an export wrote `1234567890123460` (such a percentage, as
  `123456789012345678%`, stayed text with the warning "… stays text: its numbers are too long to be
  kept exactly"). A plain whole number up to 9,223,372,036,854,775,807 (`1234567890123456`) is a
  whole number, as before.
- **Import CSV / text files** (any decimal separator) and **Import from database** (*Detect
  automatically*): whole numbers beyond 9,223,372,036,854,775,807 become exact decimals of up to 38
  digits, with or without thousands separators: `9.223.372.036.854.775.808` is
  9223372036854775808. Before, such a column became decimal numbers without a message (a CSV
  export wrote `9223372036854780000`), or it stayed text with the warning "… stays text: its
  numbers are too long to be kept exactly" (`12345678901234567890`). A number of more than 38
  digits keeps the column text with that warning, as before.
- **Import from database** with *Point* or *Comma*, also a step saved before 0.6.4 (which has
  *Point*): a decimal that a decimal number would change, such as `12345678901234.5678`, stays
  text with the warning "… stays text: its numbers are too long to be kept exactly". Before, it
  became 12345678901234.568 without a message. Other values are read as before, also 2^63 and
  10^19, which a decimal number holds.
- **Import CSV / text files** (any decimal separator) and **Import from database** (*Detect
  automatically*): a decimal with a zero before another digit, such as `00,5` or `-01,5`, is a code
  and stays text, as `00017` does. Before, they became 0.5 and -1.5. `0,5` is a number, as before.
- **Import CSV / text files** (any decimal separator) and **Import from database** (*Detect
  automatically*): amounts with the sign before the currency sign (`-$3.00`, `-€3,00`) and numbers
  without a digit before the decimal separator (`,5`, `.5`, `-,25`, `,5%`) are numbers. Before,
  such a column stayed text.
- **Import CSV / text files** (any decimal separator) and **Import from database** (*Detect
  automatically*): every value of a column decides, not only the first 1,000. A column of numbers
  like `1,50` with a `5,00 €` or a `5,00-` further down becomes numbers, and so does a column of
  such amounts whose first 1,000 values are only spaces. Before, such a column stayed text, without
  a message.
- **Import CSV / text files**: amounts such as `-€73,85` and numbers such as `,25` count for the
  file's decimal separator, as `1.234,50` does. Take a file with a few of them, a column with a
  decimal point (`7.83`) and a column of values like `716.009`, which fit both separators: that
  column is 716009 now, as the file has a decimal comma ("decimal comma (decimal point in Rate)").
  Before, the amounts didn't count, the file had a decimal point, and `716.009` was 716.009. The
  same happens in a comma-delimited file without the column with a decimal point.
- **Import CSV / text files**, *All files in a folder*: each file is read with its own decimal
  separator and date format. `1,50` in north.csv and `1.50` in south.csv are both 1.5, and
  `31.01.2026` in one file and `2026-02-01` in another are both dates (date-times too). Before,
  such a column was text, without a message. Files whose separators agree are still read together,
  as one file; a column that this leaves text gets the type of **Append** (next bullet), so
  `12,5%` in one file and `0,125` in another become 0.125 (before: text). A column with only blanks
  in a file (spaces, `""`) is empty there when another file gives it a type, as before.
- **Import CSV / text files**, *All files in a folder*: a column with different types in the files
  gets the type that **Append** gives it. A date beside a date-time becomes a date-time, a
  percentage (`12,5%`) beside a number (`0,125`) a number, and numbers exact decimals when a
  decimal number would change one of them (`12345678901234,5678` in one file, `1.5` in another).
  Types that don't fit together, such as dates in one file and whole numbers in another, make the
  column text with Append's warning, "“When” is text: it has different types in the files (date,
  integer)"; before, without a message. Such a column has the text of the files (`1,50`,
  `31.01.2026`), and a column that is text in one file (`n/a`) stays text without a message, as
  before.
- **Import CSV / text files**, *All files in a folder*: a value like `1.000` follows the other
  numbers of its column, else those of its own file. In a column of only such values, it is 1000
  in a file with decimal commas and 1 in a file with decimal points. Before, it was 1000 in both, as
  in the first file. A file whose values show no separator takes the one that the other files show:
  with a.csv of 2,500 values like `2.000` and b.csv with `2.5` in another column, `2.000` is 2.0.
  Before, the folder looked at the first 2,000 rows of all files together, and `2.000` was 2000.
  One file alone still gives 2000.
- **Replace**, *Whole cell value*: a typed number is read as **Filter rows** and **Fill empty
  values** read it. With both separators the last one is the decimal one (`1.234,5`, `1,234.5`); a
  comma alone is a decimal comma (`1,5`); a point alone is a decimal point (`1.5`), unless groups
  of three digits follow it, as in `1.000` or `1.234.567`: then it splits thousands. So `1.000` →
  `7` in a number column changes 1000 now. Before, it changed 1, and `1,000.50` was no number, so
  the column became text ("'F' was converted to text because '1,000.50' isn't a number").
- **Filter rows**, **Fill empty values** and **Replace**: a typed number with a currency sign,
  spaces or a minus at the end is read as the number alone: `€1.000`, `1.000 €` and `1.000-` are
  1000 and -1000, as `1.000` is 1000. Before, they were 1 and -1.
- **Filter rows**, **Fill empty values**, **Replace** and **Change type** (to *Decimal number* or
  *Whole number*): a number with its sign before the currency sign, such as `-$3.00`, `+$3.00`,
  `-€1.000` or `- € 3,00`, is a number, as the imports now read it. Before, **Filter rows** and
  **Fill empty values** stopped with "'-$3.00' is not a number (column 'N')", **Replace** made the
  column text ("'N' was converted to text because '-$3.00' isn't a number"), and **Change type**
  left such values empty ("… could not be converted to Decimal number …").
- **Change type** to *Text* without a format: a decimal number below 0.0001 keeps its digits,
  written without an exponent: 1e-12 becomes `0,000000000001`, and 1.2345678901234566e-07
  `0,00000012345678901234566`. Before, they became `0` and `0,0000001235` (10 decimal places). A
  32-bit decimal number (only a plugin makes them) is written with its own digits: 0.1 becomes
  `0,1`. Before, it was `0,1000000015`, and 1e-12 was `0`.
- **Fill empty values** with a fixed value: a column of exact decimals (from a database or a
  Parquet file) keeps its type, or gets only the decimal places and digits that the value needs. A
  decimal(10, 2) filled with `0` stays a decimal(10, 2); with `0,005` it becomes a decimal(11, 3).
  Before, every filled column became one of 38 digits (decimal(38, 2), decimal(38, 3); an ID of
  decimal(30, 0) a decimal(38, 0)). So an export to SQLite wrote the column as text instead of
  numbers, and a new SQL Server table got decimal(38, 2).
- **Export to Excel file**: exact decimals without decimal places, such as IDs from a database, get
  the **Whole number format**, also when only one sheet is replaced. Before, they got the **Decimal
  number format**: the ID 5 showed as `5.00`, and 12345678901234567890123 as
  `12,345,678,901,234,600,000,000.00`. A format for the single column still comes first.
- **Export to database** (SQL Server): texts for `date`, `datetime`, `datetime2`, `smalldatetime`,
  `time` and `datetimeoffset` columns are read by Tafl, the same way in every mode. Tafl reads them
  as **Change type / format** does without a format (`31.12.2025`, `2025-12-31`, with or without a
  time; `08:30:15.250`), and in the usual forms of ISO 8601 (`2025-12-31T08:30`, with or without
  seconds, up to 7 digits of a second, with `Z` or an offset, and `20251231`). A column without an
  offset gets the local time that such a text names (`2025-12-31T08:30+02:00` is 08:30); a
  `datetimeoffset` column keeps the offset. An empty text is an empty value.
- **Export to database** (SQL Server), more of these texts: a `time` column takes the time of a
  date and time in both forms (`01.10.2026 08:30`, `2026-10-01T08:30:00`), as 0.6.4's **Update**
  and **Upsert** did; a date alone is 00:00. A time alone (`08:30`, `08:30:15.5`) for a `datetime`,
  `smalldatetime` or `datetime2` column is on 1 January 1900, as SQL Server converts it. Texts whose
  meaning depends on the language or the date format (`12/31/2025`, `2025-12-31 08:30 PM`), a time
  alone for a `date` or `datetimeoffset` column, an offset beyond ±14:00 (`+14:30`) and other texts
  that Tafl can't read stop the export with a message that names the column and the text.
- **Export to database** (SQL Server), these texts in 0.6.4: **Add the rows** refused most of
  them, such as `01.10.2026 08:00` and `2025-12-31T08:30` ("A value doesn't fit its column in the
  database: a value can't be turned into the column's type"). **Update** and **Upsert** gave them
  to the server, which read them with its session's language: `01.10.2026` was 10 January 2026,
  `12/31/2025 08:30 PM` was 2025-12-31 20:30, and an empty text was 1900-01-01. A time alone was on
  the day of the run or on 1 January 1900, by the mode, and `2025-12-31 08:00 +02:00` for a
  `datetime2(7)` column was 06:00 in **Add the rows** and 08:00 in **Upsert**.
- **Export to database** (SQL Server): a time value (a column of times, not of texts) for a
  `datetime`, `smalldatetime` or `datetime2` column is on 1 January 1900 in every mode, as SQL
  Server converts a time, and keeps its fraction of a second: 08:30:15.5 is
  `1900-01-01 08:30:15.500` in a `datetime` column. Before, the driver gave it the date of the run
  and only whole seconds (`2026-11-12 08:30:15`): the result changed from day to day, and such keys
  found no row the next day.
- **Export to database** (SQL Server): a time value for a `datetimeoffset` or `date` column stops
  the export in every mode, as a time alone in a text does there: a time has no date. The message
  names the column: "The column V of dbo.T holds dates and times with their offset from UTC
  (datetimeoffset(0)), but V has times, which have no date (e.g. 08:30:15.500). Change them to
  date-times with their date first." Empty values are written. Before, a `datetimeoffset` column
  got the date of the run, the offset of this PC and whole seconds (`2026-11-12 08:30:15 +01:00`),
  and a `date` column stopped with the driver's words, which named no column.
- **Export to database** (SQL Server): date-times, times and texts with more digits of a second
  than their `datetime2`, `time` or `datetimeoffset` column holds are cut to the column's digits in
  every mode. The step warns once how many values were cut, with an example: "V: 1 value was cut to
  whole seconds (e.g. '08:00:00.5' is 08:00:00): the column V of dbo.T holds no parts of a second
  (time(0))". With several such columns, the warning lists the first 3, each with its count and an
  example, then "and 2 more columns". A text keeps up to 7 digits of a second, as before;
  date-times and times keep 6, as the driver passes no more.
- **Export to database** (SQL Server), these digits in 0.6.4: **Add the rows** refused a text with
  more digits than the column holds ("a text is too long for its column"), **Update** and
  **Upsert** rounded it (08:00:00.5 was 08:00:01), and date-times were cut without a word.
  `datetime` and `smalldatetime` columns still round values to their own steps (1/300 s, whole
  minutes), as their types say, without a warning.
- **Export to database** (SQL Server): exact decimals (from Parquet files, SQL Server imports or
  plugins) go into a text column with all their decimal places, also whole ones: `2.00` stays
  `2.00`, as SQL Server's own `CAST` writes it. (**Change type** to *Text* writes `2` and `1,5`,
  with the step's decimal separator.) 0.6.4 wrote whole ones into a `char`, `varchar`, `nchar` or
  `nvarchar` column of a given length without decimal places (`2`). A text column too short for
  them (`2.00` and `100.00` in a `varchar(3)`) now stops the export: "The column V of … holds texts
  of up to 3 characters (varchar(3)), but V has longer ones (e.g. “2.00”, 4 characters) …"; 0.6.4
  wrote `2` and `100`.
- **Export to database** (SQL Server), keys in such a text column of a table that 0.6.4 filled:
  they no longer match. **Upsert** adds the rows again, and **Update** and **Delete** find nothing,
  without a message. To keep the keys, change the column to whole numbers before the export
  (**Change type**), or update the key column of the table once to the new form.
- Some stored steps now stop with a plain message where 0.6.4 gave a result. These are **Export to
  database** (SQL Server) with a date text that Tafl can't read, or with exact decimals for a text
  column too short for their decimal places (see above), **Update** and **Upsert** with keys that
  the table's column sees as one, the modes by key with keys that differ only in the 7th digit of a
  second or with a synonym for a table of another server, **Run SQL command** with a command that
  ends the step's transaction or leaves one open, **Fill empty values** with `NaN` or `inf` in a
  column of exact decimals, and **Change type** to *Decimal number* with *stop with an error* on a
  text such as `1e400`. Their bullets are below.

### A new setting

- **Import from database** (SQL Server): **SQL Server datetimeoffset columns**. *Date-times in
  UTC*, the choice of a new step, reads the moments that a `datetimeoffset` column holds:
  `2026-10-01 08:30:00 +02:00` is 2026-10-01 06:30:00 UTC. Written back into a `datetimeoffset`
  column, the same moment is stored with the offset `+00:00`. *Text with the offset* reads the
  text of 0.6.4, in ISO form with up to 6 digits of a second (`2026-10-01T08:30:00+02:00`,
  `2026-10-01T08:30:00.123456+02:00`). A step saved by an earlier version gets *Text with the
  offset*, so it gives the same results.

### Wrong results that are now right

- **Change type** to *Decimal number* warns about every value that a decimal number rounds, also
  about values with decimal places: "Amount: 2 value(s) were rounded, e.g. '12345678901234,5678',
  '12345678901234,5677': a decimal number keeps about 15 digits (Text keeps them all)". A value of
  16 or 17 digits that a decimal number keeps, such as `0,1234567890123456`, gives no warning.
  Before, only the whole part of a text counted: `12345678901234,5678` and `12345678901234,5677`
  both became 12345678901234.568 without a warning.
- **Change type** to *Decimal number*: an exact decimal with many decimal places, such as 1.1 of a
  decimal(38, 18), counts as rounded only when its decimal number has other digits. Before, 1.1
  gave "R: 1 value(s) were rounded, e.g. '1.100000000000000000' …".
- **Change type** to *Decimal number*: a number with an exponent is checked as the same number
  without one. `4503599627370497e1` (45035996273704968 as a decimal number) and `1e-400` (0) get
  the warning about rounded values, and a number beyond the decimal numbers, such as `1e400`, can't
  be converted: "T: 1 value(s) could not be converted to Decimal number, e.g. '1e400' (now empty)"
  (or the step stops, as **Values that can't be converted** says). The text `inf` stays infinity,
  and *Whole number* says that `1e-400` was rounded to 0. Before, `1e400` became infinity, and the
  others were rounded without a warning.
- **Calculate columns**: a formula whose result has decimal places is a decimal number, as before,
  which keeps about 15 digits. When values of exact decimals lose digits that way, the step now
  warns, for each new column: "[Net]: 2 value(s) were rounded, e.g. 12345678901234.5678 to
  12345678901234.568: a formula's result with decimal places is a decimal number, which keeps
  about 15 digits (CAST(... AS VARCHAR) keeps them all, as text)". `CAST(… AS DECIMAL(38, 4))`
  doesn't keep them: its result is a decimal number too. Before, `[Amount] + 0` of a
  decimal(18, 4) made 12345678901234.5678 and 12345678901234.5677 both 12345678901234.568, without
  a message.
- **Calculate columns**: a formula that calculates with exact decimals as decimal numbers, such as
  `[A] / [B]` or `ROUND([A] / 3, 2)`, warns too when values of the column lose digits that way,
  and names the column: "[R]: 1 value(s) of [A] were rounded, e.g. 12345678901234.5678 to
  12345678901234.568: the formula calculates with them as decimal numbers, which keep about 15
  digits". The warning comes also when such values are only compared or counted, as in
  `IIF([A] > 0, [F], 0)`. Before, there was no warning.
- **Fill empty values** with `NaN`, `inf` or `-Infinity` in a column of exact decimals stops:
  "'NaN' doesn't fit column 'd': an exact decimal holds no NaN or infinity (a decimal number
  does)". Before, the column became decimal numbers without a word.
- **Export to database** (SQL Server), **Update** and **Upsert**: the check that the key columns
  identify the rows compares the keys as the table's columns do. `abc` and `ABC` in a column of a
  case-insensitive collation, `e` and `é` in an accent-insensitive one, `a` and `a ` (spaces at the
  end), `08:00:00.001` and `08:00:00` in a `datetime`, `08:00:10` and `08:00:20` in a
  `smalldatetime`, 1.001 and 1.004 in a `decimal(10,2)`, and a GUID in upper and lower case are one
  key each. The step stops with "The key columns don't identify the rows: 1 key value occurs more
  than once (e.g. K = abc)". Before, **Upsert** added both rows ("added 2 rows"), and the next
  **Update** gave both rows the values of one of them ("updated 2 rows").
- **Export to database** (SQL Server): a synonym as the table is written as the table or view it
  stands for, also in another database of the server, and also when it is written `db..table`.
  Keys find their rows and compare with the table's collation. Before, by a `datetime2(0)` key
  **Update** said "nothing changed", **Upsert** added a duplicate ("added 1 row"), **Delete** said
  "nothing changed", and a key of a case-sensitive column stopped with "Cannot resolve the
  collation conflict".
- **Export to database** (SQL Server): a synonym for a table of another server stops the modes that
  find rows by key (**Replace the rows with the same key values**, **Update**, **Upsert**, **Delete
  the rows with the same key values**) with a plain message: they need the types of its columns,
  which Tafl can read only on the connection's server. **Add the rows**, **Replace all rows** and
  **Delete the rows where a condition is true, then add** write into it as before.
- **Import from database** and **Export to database** (SQL Server): keys from a `datetime2(7)`,
  `time(7)` or `datetimeoffset(7)` column find their rows. The driver reads such values to the
  microsecond, and the modes by key now compare these keys to the microsecond. Before, 200 rows
  imported and written back by key gave "updated 20 rows, added 180 rows": 380 rows. The import
  warns once for the columns whose values have parts of a second: "K: the column holds 7 digits of
  a second, but SQL Server's driver reads only 6 (to the microsecond), so a 7th digit, if any, is
  cut (e.g. in …)" (several: "K, L and M: the columns hold …").
- **Export to database** (SQL Server), such keys: all modes by key stop when one key meets rows
  that differ only in the 7th digit ("The key columns don't identify the rows of T: 1 key value
  finds rows that differ only in the 7th digit of a second of K …"). There, **Update** and
  **Upsert** would give both rows the values of one, and **Delete the rows with the same key
  values** and **Replace the rows with the same key values** would delete both. Before, these
  modes compared exactly and found only the row whose 7th digit is 0.
- **Run SQL command** (SQL Server): the command runs in the step's transaction, and a command that
  ends that transaction, or leaves one of its own open, stops the step with a plain message. The
  command's own `BEGIN TRAN … COMMIT` (also across `GO` batches) and a `CATCH` with `ROLLBACK` and
  `THROW` work as in SQL Server Management Studio, as before. A `COMMIT` without a `BEGIN TRAN` of
  the command stops the step: "The command ended the transaction of the step with a COMMIT that has
  no BEGIN TRAN of its own (in the batch that ends in line 3), so the step stopped. What the
  command changed before the COMMIT is stored, and the statements after it in that batch ran
  without a transaction. …".
- **Run SQL command** (SQL Server): a `ROLLBACK` stops the step too, also one of a transaction that
  the command began itself (`BEGIN TRAN; INSERT …; ROLLBACK`, `IF … ROLLBACK ELSE COMMIT`, a `CATCH`
  with `ROLLBACK` but without `THROW`). A ROLLBACK ends every open transaction, also the step's, and
  undoes what the command changed in it; the message says so, and that `SAVE TRAN name` …
  `ROLLBACK TRAN name` undoes only a part. A `BEGIN TRAN` without `COMMIT` stops the step and
  undoes its changes. A procedure or an `EXEC` that ends the transaction or begins one of its own
  gets a plain message too.
- **Run SQL command** in 0.6.4: `BEGIN TRAN; INSERT …` said "Done: 1 row changed" and stored
  nothing. `INSERT 6` / `GO` / `COMMIT` / `GO` / `INSERT 7` said "Done: 2 rows changed", although
  the statements after the `COMMIT` no longer ran in the step's transaction. `INSERT 5; ROLLBACK`,
  and a `CATCH` with `ROLLBACK` but without `THROW`, said "1 row changed" and stored nothing. Not
  changed: when a statement fails after such a `COMMIT` in the same batch, the step stops with SQL
  Server's message only, and what ran before it stays (`INSERT 2; COMMIT; INSERT 3; SELECT 1/0`
  keeps 2 and 3).

### Steps that work now

- **Change type** to *Whole number*: an exact decimal whose rounding needs more than 38 digits is
  rounded, or can't be converted when it is beyond the whole numbers (empty with the warning, or a
  plain message, as **Values that can't be converted** says). So the value -0.5 of a
  decimal(38, 38) becomes -1, and 999999999999999999.5 of a decimal(38, 20) becomes
  1000000000000000000; the value -9999999999999999999999999999.9999999999 of a decimal(38, 10)
  can't be converted. Before, the step stopped with "ComputeError: overflow in decimal rounding:
  result doesn't fit Decimal(38, 10)", with both choices.
- **Formulas** on exact decimals whose result needs more digits than their type has are calculated
  again with 38 digits and the decimal places that their values use. `[Amount] * 1000` with
  123456789012.3456 of a decimal(18, 4) gives 123456789012345.6, and `[Price] * [Quantity]` of two
  columns with 18 decimal places (12.5 and 10, as Parquet files of other programs have them) gives
  the number 125. Only a result that needs more than 38 digits stops, as before. Before, the first
  formula stopped with "Overflow in multiplication of DECIMAL(18) (1234567890123456 * 1000). You
  might want to add an explicit cast to a bigger decimal.", and the second with "the result needs
  more than 38 digits, decimal places included, …".
- **Export to database** (SQL Server), **Update** and **Upsert**: a table with an `xml`,
  `geography` or `hierarchyid` column named `s` or `x`. Before, they stopped with "Ambiguous column
  name 's'." (**Delete** and the replace modes worked.)
- **Export to database** (SQL Server): exact decimals with decimal places go into a text column as
  the same text on every PC (`1.50`), with the usual length check, and into `varchar(max)`,
  `nvarchar(max)`, `text` and `ntext` columns all exact decimals do. Before, they stopped with a
  message of the driver: "Converting decimal loses precision", and for those four types "Invalid
  string or buffer length".
- **Stop** (and Ctrl+C in `tafl run`) ends a running SQL Server statement at once: a query that
  gives no row yet, a **Run SQL command** that runs long, an export that waits for a lock. The step
  ends as stopped, and an export's or a command's transaction is rolled back. Before, the statement
  ran on until it was done (a 5-second `WAITFOR` stopped after 5 s), and a command or an export
  that ended after the Stop kept its changes.

### Plain messages

- **Export to database** (SQL Server): exact decimals get the checks of whole numbers, with
  messages that name the column and its type. These are `1.50` for an `int` or `bigint` column
  ("holds whole numbers (int), but V has decimals (e.g. 1.50): they would be cut off. Round them
  first …"), `12345678901` for an `int` ("holds whole numbers from -2,147,483,648 to
  2,147,483,647 (int) … e.g. to bigint"), `12345.67` for a `decimal(5,2)` ("holds numbers of up to
  3 digits before the decimal point (decimal(5,2)) … e.g. decimal(38, 2)"), and values beyond
  `money` and `smallmoney`. Values are first rounded as SQL Server rounds them, so 999.995 doesn't
  fit a `decimal(5,2)` either.
- **Export to database** (SQL Server), these values in 0.6.4: the messages were "Converting decimal
  loses precision", "A value doesn't fit its column in the database: a number is too large …" and
  a long text about the TDS protocol ("The incoming tabular data stream (TDS) remote procedure call
  (RPC) protocol stream is incorrect …").
- **Formulas**: `STDEV.S`, `STDEV.P`, `VAR.S` and `VAR.P` (as spreadsheets name them) say which
  function to use: "there is no function STDEV.S: use STDDEV_SAMP([Value])". `STDEVP` and `VARP`
  (as SQL Server names them) name STDDEV_POP and VAR_POP. Before, the message was "there is no
  function S", and STDEVP gave "(did you mean STDDEV?)", the standard deviation of a sample.
- **Change type** to *Decimal number*: the warning about rounded values names *Whole number* only
  for values that it holds. Exact decimals get "(exact decimals and Text keep them all)", whole
  numbers beyond 9,223,372,036,854,775,807 "(Text keeps them all)". Before, all of them got
  "(Whole number and Text keep them all)", also an amount such as 12345678901234.5678.
- **Import CSV / text files** and **Import from database**: the warning "… stays text: its numbers
  are too long to be kept exactly, e.g. '…'" shows the first 39 characters of the value, then "…".
  Before, it quoted the whole value, which can have thousands of digits.
- **Import CSV / text files**, *All files in a folder*: the log names the decimal separator of each
  file when the files read a column with different ones, such as "decimal comma in north.csv,
  decimal point in south.csv". For many files it gives their number and up to three names:
  "decimal comma in 297 files (d001.csv, d002.csv, d003.csv, …), decimal point in e.csv". Before,
  it named one separator for the folder.
- **Exports** and **file actions**: a file or folder name of more than 255 characters gets "A file
  or folder name can have at most 255 characters (an emoji counts as 2): … has 266". Windows counts
  an emoji as 2 characters, so a name of 131 emoji and `.csv` has 266. Before, the message had no
  "(an emoji counts as 2)".

### Speed

- **Change type** to *Decimal number* reads numbers from texts in less time than 0.6.4, now with
  the check for rounded digits: a million amounts like `1.234,50` take 0.18 s (0.6.4: 0.41 s), and
  a million long numbers like `12345678901234,5678` 0.5 s (0.6.4: 2.2 s). **Import CSV / text
  files**: a column of a million decimals of 16 digits takes 1.4 s (0.6.4: 2.0 s); other CSV files
  take the time of 0.6.4. From 10,000 values on, reading numbers takes about 50 to 150 MB more
  memory, once (a million amounts: 220 MB instead of 155 MB).
- **Change type** to *Decimal number* of texts with an exponent: a million `1,5e3` take 0.46 s
  (0.6.4: 0.50 s). A million `1,2345E+25`, which are all rounded and now counted for the warning,
  take 1.7 s and 320 MB (0.6.4: 0.49 s and 145 MB).
- **Calculate columns** on exact decimals with decimal places checks the results for lost digits.
  `[Amount] * 2` on a million amounts of a decimal(18, 4) with 14 whole digits takes 0.20 s with
  its warning (0.6.4: 0.13 s; 245 MB instead of 200 MB), and `[c0] + 0` on a million values of a
  decimal(38, 18) 0.32 s (0.6.4: 0.26 s). Formulas on whole numbers, and on exact decimals of 15
  digits or fewer, take the same time as in 0.6.4.
- **Replace** of whole values on 4,000 whole-number columns takes 0.17 s (0.6.4: 22.5 s), and on
  300 columns 0.02 s (0.6.4: 1.7 s): **Find** and **Replace with** are read once for each type of
  column, not for each column.
- **Fill empty values** with a fixed value and **Change type** of exact decimals take about the
  time of 0.6.4 on long columns (a million values: **Fill** 0.011 s, **Change type** to *Whole
  number* 0.08 s, to *Decimal number* 0.19 s), and a little longer on many short ones: **Fill** of
  4,000 columns of 100 rows 0.20 s (0.6.4: 0.13 s), **Change type** to *Decimal number* of 4,000
  columns of 500 values of a decimal(38, 18) 8.3 s (0.6.4: 6.4 s).
- **Filter pane**: a change of a filter makes the lists of only the cards that change. Lists of big
  data are made in the background, while their cards show "…", and a closed pane, or the pane of
  the view that isn't shown, makes no lists until it comes into sight. Before, every change made
  every card's list twice, on the window's thread. **All** + **Apply** on one of 12 cards on
  1,000,000 rows froze the window for 12.7 s; now it pauses for at most 0.11 s. Half of the 787,000
  values of a column selected, then **Apply**: 29 s frozen before, now pauses of at most 0.4 s.
- **Import CSV / text files**, *All files in a folder*: each file's decimal separator comes from
  its own first 2,000 rows (0.6.4 looked at 2,000 rows of all files together). Folders of many
  files take a little longer; big ones take less memory, small ones a little more: 300 files of
  2,000 rows and 40 columns take 10.3 s and 849 MB (0.6.4: 9.5 s and 1,022 MB), 300 small files
  0.56 s and 211 MB (0.6.4: 0.45 s and 156 MB). One file of 50 rows and 5,000 columns of the new
  number forms takes 31 s (0.6.4: 21 s, when most of them stayed text).
- **Export to database** (SQL Server): the modes by key compare a key with 7 digits of a second
  (`datetime2`, `time`, `datetimeoffset`) by hashing, so SQL Server reads the whole table once
  instead of using its index. 1,000 rows into a table of 2 million rows take about 1.4 s with
  **Update** and 2.0 s with **Upsert** (0.6.4: 0.2 s). Other keys take the same time as before.
- **Export to database** (SQL Server): Tafl reads the texts for date and time columns before the
  export. For a million rows with 10 such columns among 20, these checks take 1.9 s (0.6.4: 0.34 s,
  when the texts went to the server unread); the write itself takes 30 to 60 s there.

### The window

- **Formula functions** (F1), *Groups and order*: three new entries, each with an example and a
  template to insert. *Moving average*: `AVG([Amount]) OVER (ORDER BY [Date] ROWS BETWEEN 2
  PRECEDING AND CURRENT ROW)` (with SUM: the moving sum). *STDDEV_SAMP … OVER*: the standard
  deviation of the column or of the last rows (found also as STDEV and STDEV.S). *Change in %*:
  the change from the row before, in percent, with what the first row, empty values and a 0 give.
- **Grid** and **filter pane**: a number below 0.0001 that 10 decimal places would show as 0, or
  without some of its digits, shows with an exponent and at most 15 digits, as Excel's General
  format does: `1E-12`, `-1E-12`, `4E-11`, `1.23456789012E-05` (with your decimal separator). A
  digit that only comes from computing in binary is left out, as for other numbers
  (3.0000000000000004e-13 shows as `3E-13`). Ctrl+C copies what the grid shows. Before, 1e-12,
  -1e-12 and 4e-11 showed and copied as `0`, a filter card listed them as several values `0`, and
  1.23456789012e-5 showed and copied as `0.0000123457`.
- **Filter pane**: the thresholds of **Number ranges** are read as the steps read a number typed
  into a setting (**Filter rows**, **Fill empty values**, **Replace**): `1.000` is a thousand,
  `1,000` and `1,5` are one and one and a half, `1.000.000` is a million, and `2,000,000` is no
  number (left out, as text that is no number always was). Before, the pane had a rule of its own:
  with a point as the PC's decimal separator, `1.000` was one and `1,000` a thousand.
- **Filter pane**: a threshold of **Number ranges** keeps its value when you press Enter in its
  field, which shows it with all its digits (at most 15). On a PC with a point as decimal
  separator, the field shows 1.234 as `1.2340`, so that Enter reads it back unchanged. Before, a
  threshold of 1e-12 showed as `0` and became 0, and one with more than 10 decimal places lost the
  others: 0.000674382292 became 0.0006743823.
- **Settings panel**: the boxes with a step's error, warning or note grow with their text up to 8
  lines; a longer text scrolls, and all of it can be selected and copied. A path too long for a
  line wraps and shows whole. Before, an error of 70,000 characters made its box 663 pixels high
  and left 68 pixels to the step's settings, and a long path was cut off at the box's right edge,
  without "…" or a tooltip.
- **Data panel**: the message over the data ends with "…" when it is longer than the room there,
  and its tooltip has the start of it. A word too long for its line ends with "…" there and in the
  run summary. Before, the message was cut off at the bottom.
- **Narrow window**: at the window's smallest width, a step with an info or error box no longer
  makes the window wider (before, by 13 and 27 pixels). The filter pane makes it about 70 pixels
  wider (before, 220): its cards scroll sideways when they need more room, and their line **All ·
  Possible · Excluded · None** wraps. When the pane closes, the window gets its width back (before,
  it stayed wider). Without groups, the map's group bar ends its hint with "…" and shows no ◀ ▶
  (before, it showed them around a cut hint, up to a window width of 800 pixels).
- **Closing the window** during a long calculation of a table closes it at once: the calculation
  stops, as **Stop** stops a formula or a database query. A step that can't stop in its middle,
  such as the import of a big file, ends in the background, without the window, and the program
  ends after it. Before, closing waited up to 5 seconds with the window still there, and the
  calculation went on after the window had closed.
- **Save** and **Save as**: a project file name of 244 to 255 characters can be saved. Before,
  saving stopped with "[Errno 22] Invalid argument: '…tafl…tmp'" about a temporary file. A longer
  name, which Windows doesn't allow, gets "A file name can have at most 255 characters (an emoji
  counts as 2): pppp… has 256" (the start of the name, then its length), as exports and file
  actions word the same rule. Before, it got the system's error too.

### Command line

- **Command line**: a Ctrl+C right after `tafl.exe`, `python -m tafl` or the `tafl` of a source
  install starts stops the program with "Error: Stopped" and the exit code 130. Before, a Ctrl+C in
  the first tenths of a second printed a traceback of 10 to 50 lines, and the program ended with
  the exit code 1, 3 or 130, or as a program that Ctrl+C ends (0xC000013A). Only in the first
  hundredths of a second, while Python itself starts (also in the second program that `tafl run`
  starts), can a Ctrl+C still end with a traceback.

### Tools and plugins

- Plugin API, additions (it stays at version 1): `dtypes.decimal_separator(text)` gives the
  decimal separator of a typed number, by the rule of Filter rows, Fill and Replace.
  `dtypes.plain_numbers(s, decimal)` gives the numbers of texts as text without currency signs and
  thousands separators, with all their digits (`-1234.50`). `expressions.evaluate` and
  `expressions.add_columns` take a keyword `warn` for the warning about lost digits (without it: no
  warning, as before).
- Plugin API, `tafl.api.detection`: `guess_decimals(frames, defaults)` and
  `detect_files(frames, guesses, warn)` find the decimal separators and the types of the files of a
  folder, each file with its own formats, as the CSV import does. `tafl.api.files.combine` has a
  new keyword, `prepare_each`, for work on each file before the files are put together.
- Plugin API, `tafl.api.dtypes`: `float_loses_digits` counts all significant digits of a text and
  of an exact decimal: a value with decimal places counts when its decimal number reads back with
  other digits. Before, only the whole part of a text counted, and an exact decimal with many
  decimal places, such as 1.1, counted. `rounded_to_whole` works for exact decimals near their 38
  digits (before: "overflow in decimal rounding").

## 0.6.4 – 2026-11-08

This version fixes wrong results without a message. Steps that treat numbers, dates and times as
text now use the same text on every PC, as **Pivot** writes it. Columns of different types get a
type that holds every value. Formulas, filters, imports and exports keep unsigned and very long
whole numbers and fractions of a second. Table statuses stay right after more kinds of edits. Many
technical errors are now plain messages, and some steps on tables with thousands of columns are
much faster. Some results of stored projects change: **Results that change** lists them first.

### Results that change

Where a project of 0.6.3 meets one of these changes, it gives other results now, or a step stops
with a message that says what to change.

- **Aggregate**: a *Sum* of only empty values is empty, as in SQL and in **Pivot**: in a group
  whose values are all empty, and for a table without rows. Before, it was 0. *Sum*, *Average* and
  *Median* of a column of the type *empty* are empty too. Before, they stopped the step, for
  example with "Sum needs a number column; Sales is a empty column".
- **Merge**: keys of different types, such as a number and a text, are compared as text that is
  the same on every PC, as **Pivot** writes values. The decimal number 17.0 is `17`, 1e16 is
  `10000000000000000` and -0.0 is `0`. Before, Tafl compared `17.0`, `1e+16` and `-0.0`.
- **Merge**: the decimal number 17.0 now finds the text `17`, and a text key `17.0` or `2.0` no
  longer finds the number 17.0 or 2.0. To match such texts, first make the text column a decimal
  number with **Change type**: then the keys are compared as numbers.
- **Merge**: a date-time key is compared as `2025-12-31 08:30:00`, with fractions of a second only
  when it has some, and with a time zone as its local time. Before, Tafl compared
  `2025-12-31 08:30:00.000000` and `2025-12-31 08:30:00.000000+01:00`. Keys in that form, for
  example from an earlier **Join texts**, find no match now. The step still warns that the keys
  are compared as text.
- **Merge**, *Full join* with keys compared as text: the added rows of the other table get the
  type of the key column when their key is such a text. Otherwise the key column becomes text, as
  before. A local time that the clocks skip or repeat in the column's zone counts as no date-time
  there.
- **Merge**: a time key against a date or date-time key, and a time-span key against a key of
  another type, stop the step with "… can't be compared: choose other key columns, …". This holds
  also when the key column has no values. Before, a lookup with such a column without values found
  no match. A *Full join* stopped with a technical error, or compared a time span with a text key
  as text.
- **Aggregate**, *Join texts*: values that are not text are joined as **Pivot** writes them: `2`,
  `10000000000000000`, `0`, `08:30:00.500`, `2025-12-31 08:30:00`, a time zone's local time.
  Before, Tafl wrote `2.0`, `1e+16`, `-0.0`, `2025-12-31 08:30:00.000000` and
  `2025-12-31 08:30:00.000000+01:00`. A time lost its fractions of a second (`08:30:00`), so two
  different times gave one text.
- **Clean text** and **Replace**: a column that is not text becomes text, as before, but now as
  **Pivot** writes values: `17`, `10000000000000000`, `2025-12-31 08:30:00` (a zone's local time),
  `08:30:00.500`, `1d 2h 3m`. Binary values become their text, or hex digits (`0xFF00`) when some
  are no text. Before, the text was `17.0`, `1E+16` (after *UPPER CASE*),
  `2025-12-31 08:30:00.000000+01:00`, and `08:30:00` for 08:30:00.5.
- **Filter rows**: *contains*, *does not contain*, *starts with* and *ends with* look at a text of
  each value that is the same on every PC, as **Pivot** writes it. That is `17` for the decimal
  number 17, `2025-12-31 08:30:00` for a date-time (the local time of its zone), `08:30:00.500`
  for a time and `1d 2h 3m` for a time span. So *contains* `31.12.` finds no date (that is the
  grid's format on this PC), but `-12-31` does.
- **Filter rows**, these operators in 0.6.3: they looked at `17.0`, `1e+16`, `-0.0`,
  `2025-12-31 08:30:00.000000` (with `+01:00` in a zone) and `08:30:00` for 08:30:00.5. So *ends
  with* `08:30:00` found no date-time, and *contains* `+01` found every winter time of Berlin. A
  column of time spans stopped the step.
- **Change type** to *Text*: date-times without a format keep the fractions of a second of a value
  that has some, with 3, 6 or 9 digits (`31.12.2025 08:30:00.500`); times keep theirs too. Values
  without fractions stay `31.12.2025 08:30:00`. Before, the fractions were left out, so 08:30:00.5
  and 08:30:00 gave one text. A format that you type is used as it is.
- **Replace**, *Regular expression*: in **Replace with**, a group number ends where its digits
  end: `$1_$2` is group 1, an underscore and group 2. Before, `$1_` was read as a group named
  "1_", so `PA1004` with `^([A-Z]+)([0-9]+)$` became `1004`. `${1}`, `${name}` and `$$` (a `$`
  sign) work as before, and so does a backslash, a normal character: a backslash before the number
  of a group that the expression has, such as `\1`, now gives a warning: "\1 is the text \1; group
  1 is written $1".
- **Replace**, *Regular expression*: a group that the expression doesn't have, such as `$3` or
  `$name`, stops the step with a message that names it, also in steps made with 0.6.3. Before, it
  gave empty text, without a message. *Whole cell value* and *Text inside the value* read no
  groups.
- **Append other tables**: a column with different types in the tables gets the type that
  **Unpivot** gives its value column, as long as every value stays as it is. Whole and decimal
  numbers become decimal numbers, whole numbers and exact decimals exact decimals (up to 38
  digits), and dates and date-times date-times. A table in which the column has only empty values
  doesn't count.
- **Append other tables**: any other mix of types becomes text, the same on every PC, as
  **Unpivot** writes it (`2025-01-02`, `true`, `1d 2h`). The step warns: "“Amount” is text: it has
  different types in the tables (integer, text)". Binary values whose bytes are all text become
  that text; one value that is no text makes all of them hex digits (`0x616263`). Lists and
  records beside other values stop the step.
- **Append other tables** in 0.6.3: 52 of the 105 pairs of 14 types and *empty* stopped the step
  with a technical error, such as a date beside true/false ("failed to determine supertype"). Most
  mixes with text became text without a word.
- **Append other tables** in 0.6.3 changed values without a message. A date beside a whole number
  became a number (2025-01-02 was 20090), date-times, times and time spans counts of microseconds
  or nanoseconds, and true 1. Text beside binary values became binary, and exact decimals beside
  decimal numbers decimal numbers. Whole numbers beside unsigned 64-bit numbers became 128-bit
  numbers, which only a plugin can use.
- **Import CSV / Excel / Parquet files** of a folder, and several sheets of a workbook: a column
  with different types in the files (or sheets) follows the rule of **Append**. Text gets a
  warning, such as "“Nr” is text: it has different types in the sheets (number, text)". Lists and
  records beside other values stop the import. CSV files are read as text and detected together,
  so their columns never mix types.
- **Import Excel files** and **Import Parquet files** of several files or sheets in 0.6.3: a date
  beside a whole number in Parquet files became a number (2025-01-02 was 20090), and an exact
  decimal beside a decimal number a decimal number. A number beside text in Excel sheets became
  text such as `5.0`. All this happened without a message. A date beside true/false stopped the
  import with "The files don't fit together: failed to determine supertype of date and bool".
- **Import Excel files** with several sheets: **Whole numbers as integers** and **Date-times at
  midnight as dates** convert each sheet on its own, before the sheets are put together. So a
  sheet of dates beside a sheet of numbers gives `2025-01-31` as text, with the warning. Before,
  such a date became the number 1738281600000, without a message.
- **Import Parquet files**: categories with a name of their own, as Polars 2.0 can write them,
  become text, as other categories do. Before, they stayed categories.
- **Unpivot**: a column whose values are all empty no longer decides the type of the value column,
  whatever its type: an empty text column, as a CSV import gives it, beside whole numbers leaves
  them whole numbers. With **Leave out empty values**, text with nothing but spaces doesn't count
  either. Before, all values became text; only a column of the type *empty* didn't count.
- **Unpivot**: whole numbers of different types beyond 9,223,372,036,854,775,807 (unsigned 64-bit
  numbers of a Parquet file beside ordinary ones) become exact decimals; only numbers of more than
  38 digits become text. Before, they became text.
- **Unpivot**: columns of categories beside text are text, without a message. Before, the step said
  "the columns have different types (categorical: a; text: b)".
- **Formulas** on unsigned whole numbers (see below): bit operators give the results of signed
  numbers. `~[Flags]` of 5 is -6 (0.6.3: 250 for an 8-bit column), and `[Flags] << 1` of 200 is
  400 (0.6.3 stopped with "Overflow in left shift (200 << 1)"). For 0.6.3's result of `~`, write
  `~[Flags] & 255`.
- **Export to CSV**: times keep their fractions of a second, in the text that is the same on every
  PC (`08:30:00.500`; whole seconds stay `08:30:00`). Before, 08:30:00.5 was written as
  `08:30:00`, whatever the date-time format.
- **Export to database** (SQLite) keeps fractions of a second: a time 08:30:00.5 is stored as
  `08:30:00.500000`, a date-time with nanoseconds with nine digits. Whole seconds and microseconds
  are written as before, so that keys still find the rows of earlier exports. Before, times lost
  their fractions (`08:30:00`) and date-times their nanoseconds. Different values became one, also
  as keys: an **Update** gave all rows of the same second the values of one.
- **Export to database** (SQL Server): binary values that go into a column of text (`char`,
  `varchar`, `nchar`, `nvarchar`, `text`, `ntext`) are written as hex text, such as `0x6162`, in
  every mode, as the CSV export writes them. Binary keys find the rows that hold that text. Hex
  text too long for its column stops the export with a message that names the column.
- **Export to database** (SQL Server), binary values for a column of text in 0.6.3: the bytes were
  read as characters without a message. `ab` became `ab` in a `varchar` column and `扡` in an
  `nvarchar` or `ntext` one. **Update** and **Upsert** wrote `?` into `varchar` columns, and `text`
  and `ntext` columns stopped the export with a technical error or a message about memory.
- **Tables that are off**: when tables use each other in a circle and one of them uses a table
  that is off, or skipped, every table of the circle is *skipped*, whichever table you select
  first. So `tafl run` ends with exit code 0, whichever tables you run. A circle without such a
  table is still an error.
- **Tables that are off** in a circle in 0.6.3: a table of the circle was *skipped* or had the
  error "Circular reference: B → A → B", by the table calculated first. `tafl run` gave the error
  (exit code 1), and `tafl run --table B` skipped it.
- **Circular reference** through a step after **Skip the rest if a table is empty**: table A uses B
  in such a step, and B starts from A. On a day without rows, A skips its rest and is ok, and B
  has the error "Circular reference: B → A → B", whichever table you select first. `tafl run` ends
  with exit code 1, also with `--table A` or `--table B`. Before, B was ok or had the error, by the
  table selected first, and `tafl run` and `tafl run --table A` ended with 0.
- Some stored steps now stop with a plain message where 0.6.3 gave a result. These are
  **Change type** to *Date* with `dmyyyy`, `dmyy` or `yyyymd`, and **Change type** of dates to
  *Text* with a number format such as `0.000`, `00000` or `#,##0`. So are **Filter rows** with a
  value on a column of lists or records, and **Fill empty values** with a fixed value on a column
  of records. Their bullets are below.

### A new setting

- **Import from database**: **Detect numbers and dates in text columns** has a **Decimal
  separator**, shown when detection is on. *Detect automatically*, the choice of a new step, reads
  numbers as the CSV import does. A column whose values show a decimal comma (`123,40`) has one,
  and the step names it ("Decimal comma in Price"). Before, `123,40` stayed text: only a decimal
  point was read.
- **Import from database**, **Decimal separator** *Detect automatically*: amounts (`1.234,50 €`) and
  percentages (`12,5%` is 0.125) become numbers, and whole numbers with thousands separators
  (`1,000`) whole numbers. A column whose values fit both (`1.000`) keeps the decimal point.
- **Import from database**, **Decimal separator**: *Point* and *Comma* read only numbers and dates,
  with that separator. A step saved by an earlier version gets *Point*, which reads as before. So a
  project that turned such texts into numbers with its own steps (**Replace**, **Change type**)
  gives the same results.

### Wrong results that are now right

- **Change type** to *Date* or *Date and time*: with a format of digits only, such as `yyyymmdd`,
  `ddmmyyyy`, `yymmdd` or `yyyymmddhhmmss`, a whole number is read as its digits. So 20260131 with
  `yyyymmdd` is 31 January 2026, and 1012026 with `ddmmyyyy` is 1 January 2026: the lost leading
  zero comes back. Whole decimal numbers, as an Excel import gives them, work the same way.
- **Change type** to *Date*, numbers with a format of digits only: a number with decimal places
  becomes empty with the usual warning. Before, the format was ignored: 20260131 became a day in
  the year 57370, and 1012026 the 30 October 4670, without a message. Without a format, or with
  separators such as `dd.mm.yyyy`, numbers are Excel day numbers, as before.
- **Change type** to *Date*: a text read with a format of digits only needs exactly its digits.
  One with fewer or more becomes empty with the usual warning. Before, the text `1012026` with
  `ddmmyyyy` became 10.12.0026, and `10126` with `ddmmyy` 10.12.2006, without a warning.
- **Change type** to *Date*: a format of digits only needs `dd` and `mm`. So `dmyyyy`, `dmyy` or
  `yyyymd` stop the step with "The date format “dmyyyy” has no separators, so each part needs all
  its digits: use dd and mm, not d and m (…), e.g. ddmmyyyy". Before, the number 1012026 with
  `dmyyyy` became 30.10.4670, and the text `1012026` 10.12.0026, without a message.
- **Change type** to *Date*: a number whose Excel day is not in the years 1 to 9999 (above
  2958465, which is 31.12.9999), NaN and infinity become empty with the usual warning. For such
  numbers it adds: "Numbers are Excel day numbers, up to 2,958,465 (31.12.9999): for a number such
  as 20260131, give the format yyyymmdd". With *stop with an error*, the step stops with that
  message.
- **Change type** to *Date* in 0.6.3: 20250101 became a day in the year 57342 without a warning,
  and an export to Excel then stopped. Very big numbers, NaN and infinity stopped the step with
  "conversion from f64 to i64 failed", also with *become empty*.
- **Change type** to *Whole number* says how many values it rounded, with up to three of them:
  "Amount: 2 value(s) were rounded, e.g. '2.5', '-0.5': a whole number has no decimal places
  (Decimal number and Text keep them)". Values are rounded half away from zero, as before (the
  text `1.000,5` becomes 1001). Before, there was no warning.
- **Formulas** on unsigned whole numbers (Parquet files of other programs can have them, for
  example unsigned 64-bit IDs): `-[Id]` is -1 for the Id 1, and `-[Id] < 0` keeps those rows.
  Before, it was 18446744073709551615, and the condition kept no row, without a message.
- **Formulas** on unsigned whole numbers are now calculated as signed ones, so `[Id] + 1` on
  18,446,744,073,709,551,615 and `0 - [Id]` give the right number. Before, they stopped with
  "Overflow in addition of UINT64" and "Overflow in subtraction of UINT64".
- **Formulas** on unsigned 128-bit whole numbers (only a plugin makes them): up to
  170,141,183,460,469,231,731,687,303,715,884,105,727 they are calculated as signed numbers. So
  `[v] - [w]` with a signed 64-bit number keeps all its digits, `-[v]` is negative, and
  `SUM([v]) OVER ()` is a whole number. Before, the difference gave a rounded decimal number
  (-9.223372036854776e+18), and the sum a decimal number (72.0). `-[v]` stopped with "the whole
  number 340,282,366,920,938,463,463,374,607,431,768,211,384 is too big".
- **Formulas** on a column of unsigned 128-bit whole numbers with a bigger number stop with a plain
  message that names the column and its highest number. This is so for a formula that mixes the
  column with signed numbers, compares it with another column, or takes `-x` or `a - x` of it (also
  `subtract(a, x)`). Before, such a formula gave a rounded decimal number, a wrong comparison
  (2^127 + 5 = 2^127 - 1 was true) or a wrong number (`-[v]` gave 2^128 - v), without a message.
- **Formulas**: `SUM([v]) OVER ()` of exact decimals stops with the plain message "the result needs
  more than 38 digits …" when the sum needs more digits, also with only the decimal places that the
  values use. Before, it gave a text of 39 digits (120000000000000000000000000000000000000),
  without a message.
- **Formulas**: a window sum of exact decimals that fits only with the decimal places that the
  values use is a decimal number (about 15 digits), as in 0.6.3. Whole numbers of a plugin's
  128-bit columns still keep a sum of 39 digits as text.
- **Pivot** and **Aggregate**: a sum of whole numbers of 128 bits (only a plugin makes them) beyond
  their range stops the step. The message is the one that other whole numbers give: "… too big for
  a whole number (at most 170,141,183,460,469,231,731,687,303,715,884,105,727)". Before, the sum
  wrapped around without a message: 2^127 − 1 + 5 gave
  −170141183460469231731687303715884105724, and 2^128 − 1 + 2 gave 1.
- **Instant filters**, **Add as step** on a column with a time zone: a time period (year, quarter,
  month, week, date) is taken in the local time of the column's zone, as the card groups it.
  Before, the step used this PC's time zone. So 2025-01-31 23:30 UTC was February in Berlin, and
  the January of a UTC column kept other rows.
- **Instant filters**, **Add as step** of a value of a column with a time zone keeps its row.
  Before, the step kept no row, because it read `TIMESTAMP '2025-01-31 23:30:00+00:00'` without
  its offset. With the PC in the column's zone, it kept the other row of a time that a clock
  change repeats.
- **Instant filters** on a column with a time zone: a picked value keeps its moment in every zone,
  also in **Show only rows where …** of the grid. Filters saved before keep their rows.
- **Instant filters** in 0.6.3, where the time-zone rules of Python and of Polars differ (for
  example America/Vancouver, Edmonton and Winnipeg from 2026-11-01, Africa/Casablanca from
  2026-09-20, Europe/Chisinau since 2022): a picked value was stored as another moment. Picking
  30.11.2026 23:30 in Vancouver kept the row of 22:30, or no row, and **Add as step** made a step
  that kept no row.
- **Instant filters**, **Add as step** of a value with nanoseconds, such as 08:30:00.000000001, of
  a date-time or a time of day keeps its row, and so does **Show only rows where …** in the grid.
  Before, 08:30:00 and 08:30:00.000000001 were two values in the card but stored as one. So the
  card and the step kept the row of 08:30:00.
- **Instant filters**, **Add as step** of a time span keeps its rows. Before, 1 µs made a step that
  stopped with "extract specifier "e" not recognized". 1 ns and 2 ns were both stored as 0 s, so
  the card kept no row and the step both. 300 years and 1 µs lost the µs, and the card kept no row.
- **Instant filters**, **Add as step** of a pattern: `\w`, `\d` and `\s` are the letters, digits
  and spaces of all languages, as in the card. Before, the step took those of ASCII only: `^\w+$`
  kept Straße and ä in the card only, and `\d` the Arabic-Indic digits ١٢٣.
- **Instant filters**, **Add as step** of a pattern: a repetition with spaces, such as `^a{1, 2}$`,
  is one in the step too; before, the step read it as the text "a{1, 2}". A named group
  `(?<name>…)` and a character written `\u{E4}` or `\u00E4` make steps too; before, these steps
  stopped with "invalid perl operator" and "invalid escape sequence".
- **Instant filters**: where a step can't keep the card's rows, the card says why ("Not added as a
  step: …") and no step is made. This is so for a pattern with `\b` or `\B`, with a flag other
  than i, m, s and U such as `(?x)`, or with a repetition of a repetition such as `a{2}{2}`.
  Before, such steps stopped with "invalid perl operator" or "bad repetition operator".
- **Instant filters**: time spans, or date-times with a time zone, that differ by less than a
  microsecond make no step either, as a step compares these to the microsecond.
- **Instant filters**: where a step could keep other rows than the card, **Add as step** first runs
  it on the data at the selected step. This is so for patterns, time periods, date-times with a
  time zone or with nanoseconds, times of day and time spans, up to 1,000 picked values. Where the
  rows differ, the card says "a step would keep other rows than the filter: 1 of the 2 rows here";
  where the step would stop on the data, it says that.
- **Instant filters** in 0.6.3 made such steps: the quarter of 1969-12-31 23:59:59.999999999 was
  1969 Q4 in the card and 1970 Q1 in the step. `^\w+$` in the step didn't match the letters of
  Unicode 15.1 and 16, such as U+13460.
- **Instant filters**: **Add as step** also runs the step first, for any number of values, where a
  stored value isn't a value of the column's type. Only a project file can hold one, such as a
  number on a column of categories or a whole number beyond the column's type. A text with the
  character U+0000 or a broken character is refused. Before, such steps stopped at every run or
  kept other rows. Filters that 0.6.3 saved keep their rows.
- **Filter rows**: a typed date-time with more digits than its column holds keeps them and is
  compared exactly. In a column of milliseconds (Parquet files and Excel imports can have them),
  `2025-01-01 08:30:00.0005` equals no value and is between 08:30:00 and 08:30:00.001. Before, the
  digits were cut without a message: *equals* found 08:30:00, and *is greater than or equal to*
  kept it, while *does not equal* and *is less than* left it out.
- **Filter rows**: the same exact comparison for `2025-01-01 08:30:00.000000001` in a column of
  microseconds, for a date-time parameter such as `{Now}` in a column of milliseconds with a time
  zone, and for digits below a nanosecond.
- **Fill empty values**: a typed date-time with more digits than its column holds makes the
  column's unit finer, so that it keeps its digits and the other values stay as they are. When a
  value of the column doesn't fit the finer unit (nanoseconds reach only from 1677 to 2262), or the
  value has digits below a nanosecond, the step stops with a message. The same for a date-time
  parameter such as `{Now}`. Before, the fill cut the digits without a message:
  `2025-01-01 08:30:00.0005` was written as 08:30:00.
- **Filter rows** and **Fill empty values**: in a column with nanoseconds and a time zone, a typed
  date-time near 1677 or 2262 is the moment of its local time. East of UTC, the local time can be
  after 2262-04-11 23:47:16.854775807, the last moment of nanoseconds, while the moment is before
  it. West of UTC, the same happens before 1677-09-21 00:12:43.145224192.
- **Filter rows** and **Fill empty values** in 0.6.3 (new in that version): such a local time with
  digits below a microsecond became another moment without a message. It was 23 minutes 40 seconds
  off in Lord Howe and 3 minutes 58 seconds in New York. *Equals* found no row, *is less than* found
  the value itself, and the fill wrote the other moment.
- **Filter rows** and **Fill empty values**: a typed date-time in the last microsecond at either
  end of nanoseconds, such as `1677-09-21 00:12:43.145225` or `2262-04-11 23:47:16.854775807`, is
  inside them. The fill keeps a column of nanoseconds, and **Filter rows** compares to the
  nanosecond. One just after the last nanosecond, such as `2262-04-11 23:47:16.854775808`, is after
  every value of such a column; the fill says that its digits below a microsecond need
  nanoseconds.
- **Filter rows** and **Fill empty values**, the ends of nanoseconds in 0.6.3 (new in that
  version): the fill made the column microseconds and cut `.854775807` to `.854775` without a
  message. When a value of the column had digits below a microsecond, it stopped ("doesn't fit
  column …: nanoseconds reach only from 1677 to 2262"). **Filter rows** compared in microseconds:
  `1677-09-21 00:12:43.145225` equaled 00:12:43.145225001 too, and
  `2262-04-11 23:47:16.854775808` equaled the values of its microsecond.
- **Filter rows**: on a text column, *is greater than* and *is less than* (and *or equal to*)
  compare text, character by character, as before. With a value that reads as a number, a date or
  a time, such as `-16`, `31.03.2026` or `08:30`, the step now warns that the column holds text.
  Before, there was no warning: `-14,2` *is greater than* `-16` was false, and `8:15` *is less
  than* `08:30` too.
- **Filter rows**, this warning: for a number or a date it says that **Change type / format**
  before the step makes it compare numbers or dates. For a time, which **Change type** doesn't
  make, it names a formula for **Filter rows by formula**, such as
  `TRY_CAST([Start] AS TIME) < TIME '08:30'`.
- **Filter rows**, this warning: a number has a digit, so words such as `nan` or `inf` give no
  warning. Of many such conditions, the step warns for the first three, then in one line: "3,997
  more conditions compare texts character by character: 'c3', 'c4', 'c5', …". *Equals*, *is one
  of* and *contains* stay without a warning.
- **Merge**: lists and records (from Parquet files or plugins) match only keys of exactly their own
  type, value by value, as before. Against other keys, the step stops: "'Tags' holds list values,
  which can't be compared with 'CustNo': choose other key columns". A plugin's own values can't be
  keys at all.
- **Merge** in 0.6.3 compared a record as a text without its field names, so `{a: 1}` matched
  `{b: 1}`, also in a *Full join*. A *Full join* of a record of two fields against a text key
  stopped with a technical error. A list stopped with a message in Polars' words, and a plugin's
  values with a technical error.
- **Merge**, a *Full join* that matches one column of this table with two columns of the other
  table: when the first pair makes the column text, a row only in the other table gets the second
  key as text. That is the text of the value in its own column's type, with every digit: `2.5`,
  `0.1`, `17.00`, `2025-01-04`, `18446744073709551615`.
- **Merge**, such a *Full join* in 0.6.3: it stopped with "the keys … don't fit in one column" when
  the value didn't fit the column's first type (2.5 for whole numbers). It wrote the others in that
  type (`17` for `17.00`, `1.00` for 1 against exact decimals).
- **Append**, **Unpivot** and the folder imports: a date after 2262 (such as `31.12.9999`) beside
  date-times in nanoseconds with a time zone (as other programs write them to Parquet files) gives
  date-times in microseconds, which hold both. Before, **Append** and the folder imports made that
  date empty without a message, and **Unpivot** stopped with a technical error.
- **Fill empty values** with a fixed value leaves a column without empty cells as it is. Before, it
  could change the column's type (whole numbers became decimal numbers with the value `1,5`) or
  stop the step, although no cell got the value.
- **Fill empty values** with a value that a column of fixed values (a plugin's list of allowed
  values) doesn't hold stops the step. The message names the column's values: "'XL' doesn't fit
  column 'Size': it holds only these values: 'S', 'M', 'L'". Before, its empty cells stayed empty
  without a message.
- **Export to Excel file**: whole numbers and exact decimals with more than 15 significant digits
  stay numbers, and the step warns how many of them each column has. To keep all their digits,
  change the column to text before the export. Excel keeps 15 significant digits: the file holds
  9007199254740992 for 9007199254740993, and 1.234567890123457E+19 for 12345678901234567890.1234.
  Also when only one sheet of a workbook is replaced. Decimal numbers are not counted. Before,
  there was no warning.
- **Export to database** (SQL Server): the ODBC driver passes fractions of a second to the
  microsecond. When values have finer digits and their column could hold them (`datetime2`, `time`
  or `datetimeoffset` with 7 digits, as in a new table), the step warns how many values were cut,
  with an example. Before, the digits were lost without a word.
- **Export to database** (SQL Server): two keys that differ only below a microsecond are one key
  now, as the column holds them, so **Update** stops with the message about repeated keys. Before,
  an update by such keys changed the rows of the other key too.
- **Export to database** (SQL Server): categories (from a plugin, also categories with a name of
  their own) keep their characters in `char` and `varchar` columns in **Add the rows** and the
  replace modes, as texts do. Before, they went in this PC's code page without a message: `Łódź`
  became `Lódz` in a Polish column and `日本` became `??` in a UTF-8 one.
- **Export to database** (SQL Server): a category too long in bytes for a UTF-8 column now stops
  the export with SQL Server's message, which names the column. Before, it was cut (`ääää` became
  `ää` in a `varchar(5)`). **Update** and **Upsert** wrote categories right before.
- **Import CSV / text files** and **Import from database** (**Detect numbers and dates**): a
  date-time with nanoseconds keeps them (`2025-01-01 08:30:00.000000001`), as the SQLite export
  writes them. A column with a date-time beyond 1677 to 2262, the years of nanoseconds, keeps
  microseconds, and the step says that the digits below a microsecond were cut. Before, they were
  cut without a message, also when a SQLite export was read back.

### Table statuses

- **Redo** of deleting a table gives the tables that used it their error again ("Table … does not
  exist"), also when the Redo comes after the calculation of the **Undo**. Before, they kept their
  "ok" until you selected them.
- On the map, **Del** on arrows into tables that are not selected (arrows selected with Shift+drag
  or Ctrl+click), followed at once by Ctrl+1 (or **Tables**), no longer leaves those tables and the
  tables that use them with their old status. Before, a table without steps could still show
  "ok".
- **Rename** a table: the tables that use it show the new name in their messages ("uses “Sales”,
  which is turned off"). A step that names the table in a project file written by hand uses no
  table now, as it says. Before, they kept the old name and their old status until you selected
  them.
- **Undo** and **Redo** of moving tables on the map, of groups and of notes calculate no table
  again: nothing that a calculation reads changed. Before, the moved table and the tables that use
  it were calculated again.
- **Tables that are off** in a circle (see **Results that change**): the message of a skipped table
  names the way to the table that is off, for example "uses “C”, which is turned off". It follows
  edits of the tables on that way. Without a circle, the messages are as before.
- **Circular reference**: each table of a circle names the circle from itself, for example
  "Circular reference: A → B → A" for *A* and "B → A → B" for *B*. This holds whichever table you
  select first, and whichever tables `tafl run` runs. Before, all tables of a circle named it from
  the table calculated first.
- **Circular reference**: when an earlier step of table *A* of a circle fails (a missing file), *A*
  keeps that error, and *B* still names the circle. Before, *B* said "Table 'A' has an error: …" or
  "Circular reference: A → B → A", by the order.
- On the map, the box of a deleted table (shown a moment longer) has the status of its own result.
  This holds also when another table has the deleted table's id as its name (a table named `t5` in
  a project file written by hand). Before, it could show the status of that other table, for
  example "off".

### Steps that work now

- **Number rows**: with *Number the groups*, **New column** can be one of the group columns: the
  numbers replace that column in its place, as they do with *Number the rows*. Before, the step
  stopped with `ColumnNotFoundError: "Region" not found`. Another column of that name is replaced
  as in 0.6.3: the numbers come after the other columns, so stored projects keep their column
  order.
- **Formulas**: two exact decimals with different decimal places can be compared and added, for
  example `[Big] = [Rate]` with 12345678901234567890123 and 1.500000000000000000 (18 decimal
  places, as Parquet files of other programs often have them). Before, the formula stopped with
  "Casting value "12345678901234567890123" to type DECIMAL(38,18) failed: value is out of range!".
- **Formulas**: when such values need more than 38 digits together (23 digits and 18 decimal
  places in use), the formula stops with the plain message "the result needs more than 38 digits,
  decimal places included, …". So does `CAST([Big] AS DECIMAL(38, 18))`.
- **Formulas**: exact decimals of other widths work too: `[Amount] + [Rate]` of a DECIMAL(18,2)
  with 123456789012345.67 and a DECIMAL(18,4), and `[Id] + 1.5` of a DECIMAL(18,0) with 18 digits.
  Their results are decimal numbers, as for other exact decimals with decimal places. Before, these
  stopped with "Casting value "123456789012345.67" to type DECIMAL(18,4) failed: value is out of
  range! …".
- **Formulas**: a time of day can be compared with a time and gets an interval:
  `[Time] > TIME '12:00:00'`, `[Time] BETWEEN TIME '07:00' AND TIME '09:00'`,
  `[Time] + INTERVAL 1 HOUR` and `DATE '2025-01-01' + [Time]` work. Before, they stopped with
  "Cannot compare values of type TIME_NS and type TIME - an explicit cast is required". BETWEEN
  and `+` stopped with messages of the same kind ("Cannot mix values of type TIME_NS and TIME …",
  "No function matches … '+(TIME_NS, INTERVAL)' …").
- **Formulas** on a time column with digits below a microsecond: its times keep them. The message
  says what to write: "[N] holds times with nanoseconds, which a formula compares with a time only
  by = and IN: write CAST([N] AS TIME), or a time as TIME_NS '12:00:00'". A formula with TIME_NS
  compares to the nanosecond, as before.
- **Clean text** and **Replace** work on time spans, and on binary values that are no text. Before,
  these stopped the step with a technical error (in **Replace**: "Invalid regular expression:
  invalid utf8").
- **Change type** to *Text*: a time span becomes `1d 2h 3m`, as **Pivot** writes it. Before, the
  step stopped with "casting from Duration('μs') to String not supported". Dates with a format that
  has a time, such as `dd.mm.yyyy hh:mm`, are written at midnight, `31.12.2025 00:00`, as Excel
  does. Before, the step stopped with a technical error that named an internal `col("value")`.
- **Export to CSV** writes time spans as text that is the same on every PC (`1d 2h 3m`, as
  **Pivot** writes them). Before, a column of time spans stopped the export with "datatype
  duration[μs] cannot be written to CSV".
- **Export to database** (SQLite) finds the rows by up to 1,999 key columns. Before, it stopped
  with "Expression tree is too large (maximum depth 1000)". This came with 500 key columns in
  **Replace the rows with the same key values** and **Delete the rows with the same key values**,
  and with 999 in every mode by keys.
- **Export to database** (SQL Server) finds the rows by more than 32 key columns (16 before SQL
  Server 2016). Before, it stopped with "The index 'tafl_stage_…_keys' on table '#tafl_stage_…'
  has 40 columns in the key list. The maximum limit for index key column list is 32.".
- **Export to database** (SQL Server), **Delete the rows with the same key values**: decimals in a
  column that isn't a key no longer stop the delete when the database column holds whole numbers.
  Only the keys are written. Before: "The column Price of … holds whole numbers (int), but Price
  has decimals (e.g. 1.5): they would be cut off …".
- **Export to database** (SQL Server): a new table holds whole numbers beyond
  9,223,372,036,854,775,807 (unsigned 64-bit numbers of a Parquet file): their column is
  `decimal(20, 0)`, or `decimal(38, 0)` for 128-bit numbers of a plugin. Such numbers also go into
  an existing column that holds them: a text column gets their digits, a decimal column with enough
  digits the exact value. Before, the export stopped with "int too big to convert", or for a
  `decimal(19, 0)` column with a message about the TDS protocol.
- **Export to database** (SQL Server): texts and other values go into columns of the old types
  `text` and `ntext`, in every mode. Numbers, dates and true/false are written as **Add the rows**
  writes them (`1`, `1.5`, `2025-12-31`, `1` for true), also categories and columns whose first
  value is empty.
- **Export to database** (SQL Server), `text` and `ntext` columns in 0.6.3: every export of texts
  into such a column stopped with "There is not enough memory for this. Close other programs, then
  calculate again." So did categories and columns whose first value was empty in **Add the rows**.
  **Update** and **Upsert** of numbers and dates stopped with "Operand type clash: int is
  incompatible with text".
- **Import CSV / text files**: a file whose lines end with a carriage return alone (as some old
  programs write them) is read. Before, it gave no rows and no message.

### Plain messages

- **Formulas**: a date function on a column of text, such as `QUARTER([Date])`,
  `STRFTIME([Date], '%Y')`, `DATE_DIFF('day', [Date], DATE '2026-12-31')` or
  `EXTRACT(YEAR FROM [Date])`, says what to do. The message is "QUARTER needs a date, but [Date]
  holds text: change its type to a date before this step, or write CAST([Date] AS DATE)".
- **Formulas**, date functions on text in 0.6.3: the message was DuckDB's, "No function matches the
  given name and argument types 'quarter(VARCHAR)'. You might need to add explicit type casts."
  For STRFTIME it was "Could not choose a best candidate function …".
- **Formulas**: `[Date] > DATE '2025-01-01'` on a column of text says "[Date] holds text, not a
  date: …". So do `[Date] BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'` and
  `COALESCE([Date], DATE '2025-01-01')`. Before, DuckDB said "Cannot compare values of type VARCHAR
  and type DATE - an explicit cast is required" or "Cannot mix values of type VARCHAR and DATE …".
- **Formulas**: in a formula with more columns of text, the hint names the column that needs
  another type. A function or operator that needs numbers, such as `ROUND([A], 2)` or `[A] * 2`,
  says so the same way.
- **Formulas**: `[A] + [B]` on texts says "[A] and [B] hold text: to join text use || or CONCAT();
  to add numbers, change their type to numbers before this step, or write CAST([A] AS DOUBLE)".
  Before, it gave DuckDB's message "No function matches the given name and argument types
  '+(VARCHAR, VARCHAR)' …", with "— to join text use || or CONCAT()" at its end.
- Lists, records and a plugin's own values stop **Join texts**, **Clean text**, **Replace** and
  **Change type** to *Text* with a plain message. Examples: "“Tags” holds list values, which Join
  texts can't join", "Tags: the column holds list values, which can't become text". Before, lists
  and a plugin's values stopped these steps with a technical error. Records became text such as
  `{1,"a"}`, without their field names.
- **Change type** of dates or date-times to *Text* with a number format, such as `0.00`, `0.000`,
  `#,##0.000`, `00000` or `#,##0`, stops with a plain message. So does a format that writes no part
  of a date (`hh:mm` for dates). The message is "When: the format '0.000' writes no part of a date.
  Use codes such as dd.mm.yyyy hh:mm:ss".
- **Change type** to *Text* with such formats in 0.6.3: `0.00`, `#,##0.00`, `0%` and `hh:mm` for
  dates stopped with a technical error that named an internal `col("value")`. `0.000`,
  `#,##0.000` and `0.000000` wrote the fractions of a second (`0.500`, `#,##0.500`) without a
  message, and `00000` or `#,##0` gave that text for every date.
- **Change type** of date-times to *Text* with a fraction of a second that can't be written, such
  as `hh:mm:ss.00`, stops with "When: date-times can't be written with the format 'hh:mm:ss.00'.
  Use codes such as dd.mm.yyyy hh:mm:ss, and .000, .000000 or .000000000 for fractions of a
  second". Before, it stopped with a technical error.
- **Change type**: the examples in its warnings are different values: "e.g. 'x', 'y', 'z'". Before,
  a value could be named twice ("e.g. 'x', 'x', 'y'").
- **Change type**: a column that can't become a number, a date or true/false is named in plain
  words: "W: a date-time column can't become a number". Before, the message named the technical
  type, such as "a Datetime(time_unit='us', time_zone=None) column".
- **Filter rows** on a column of lists or records (a Parquet file can have them): for every
  operator except *is empty* and *is not empty*, the step says that it can't compare the column
  with a value. It names a formula for **Filter rows by formula** that can, such as
  `LIST_CONTAINS([Tags], 'a')`, `LIST_CONTAINS([Ids], 1)` or
  `STRUCT_EXTRACT([Person], 'name') = 'a'`.
- **Filter rows**, this formula: its value is of the type of the items or of the record's first
  field, and `LEN([Tags]) > 0` where a type has no such value. A column of a plugin's own values
  gets a plain message too.
- **Filter rows** on lists, records and a plugin's own values in 0.6.3: most operators stopped with
  a technical error ("cannot cast List type", "'is_in' cannot check for Struct…", "cannot cast
  'Object' type"). Some compared without a message: *is one of* took the typed values as one list
  (`a;b` kept only the list [a, b]), and *equals* and *is greater than* compared records as text.
- **Fill empty values** with a fixed value on a column of lists or records says that a typed value
  can't be used with it, as for time spans. Before, it stopped with a technical error ("cannot
  cast List type", "conversion from `struct[2]` to `str` failed"), or made every record text, such
  as `{1,"a"}`, without a message. *Fill down* and *fill up* work on such columns as before.
- **Export to CSV**: columns of lists or records stop the export with a plain message that names
  them ("A CSV file can't hold lists or records: Tags and Pair have them. Remove these columns
  before this step …"), and the file stays as it was. Before, the message was "CSV format does not
  support nested data", without the columns.
- **Export to database**: values that SQLite or SQL Server can't store stop the export with a plain
  message that names the column, before anything is written (a new table isn't made). These are
  time spans, lists, records and values of a plugin's own type, and in SQLite whole numbers beyond
  9,223,372,036,854,775,807 and a table of more than 2,000 columns.
- **Export to database**, such values in 0.6.3: the messages were the drivers' words, such as
  "Error binding parameter 1: type 'datetime.timedelta' is not supported", "Python int too large to
  convert to SQLite INTEGER" or "too many columns on wide". For a new SQL Server table they were
  even "casting from Duration('μs') to String not supported" or "Unknown object type dict during
  describe".
- **Export to database** (SQL Server): a whole number outside the range of its column of whole
  numbers stops the export with a message. It names the column, its range (`bit` 0 and 1,
  `tinyint` 0 to 255, and so on for `smallint`, `int` and `bigint`) and a type that holds the
  values. Before: "A value doesn't fit its column in the database: a number is too large for its
  column, or has too many digits", without the column, or "int too big to convert".
- **Export to database** (SQL Server): whole numbers beyond 9,223,372,036,854,775,807 (from a
  Parquet file or a plugin) that a column can't hold stop the export with a message that names the
  column. A `float`, `real`, `money` or narrower `decimal` column gets the advice of a wider type,
  a `sql_variant` column the advice to make the data's column text. Before: "int too big to
  convert".
- **Export to database** (SQL Server): columns of dates, times, ids, xml or binary values say that
  they can't take whole numbers beyond 9,223,372,036,854,775,807. Whole numbers of more than 38
  digits stop the export, also before a new table is made, with the advice to keep them as text.
- **Import CSV / text files**: a quote out of place stops the import with a message that names and
  shows the line, and says how such a value is written in a CSV file. That is a quote in a value
  that doesn't start with one (`24";Monitor`), or text after the closing quote (`"24"x`). A value
  with a pair of quotes (`24" and 27"`) is read as before.
- **Import CSV / text files**, a quote out of place in 0.6.3: the message was "CSV malformed:
  expected 3 rows, actual 5 rows, in chunk starting at row_offset 3, length 39". With text after
  the closing quote, it was "could not parse `"24"x` as dtype `str` at column 'column_0' (column
  number 1)".
- **Import CSV / text files**: a value that starts with a quote that is never closed (`1;"Mouse;5`)
  stops the import with a message that names and shows the line. Before, the message was "could
  not parse `"Mouse;5`", without the line.
- The grid shows *list*, *record* and *object* under the names of columns of lists, records and a
  plugin's own values, and *text* for categories (from plugins). Messages use these words ("“Tags”
  holds list values, which can't be split"). Before, they showed Polars' names, such as
  `list(string)`, `struct({'a': int64})`, `categorical` and `enum(categories=['a', 'b'])`.
- **Merge**: the warning about keys compared as text, and the messages about keys that can't be
  compared or don't fit in one column of a *Full join*, name the types with the words of the grid.
  Examples: "'Customer' (integer) and 'CustNo' (text) are compared as text", "'A' (duration) and
  'K' (text) can't be compared: …". Before: `(Int64)`, `(String)`, `(Duration(time_unit='us'))`.
- **Merge**: categories against text keys give no warning, as both types are called text. Before:
  "'A' (Categorical) and 'K' (String) are compared as text".
- **Merge**: the message about rows without a match names their keys as **Pivot** writes them:
  `17`, `10000000000000000`, `false`, `08:30:00.500`, `1d 2h`, a time zone's local time. Binary
  values are shown as their text when all bytes of the key column are text (`abc`, as **Merge**
  compares them with text keys), else as hex digits (`0x00FF`).
- **Merge**, these keys in 0.6.3: `17.0`, `1e+16`, `False`, `b'abc'`, `b'\x00\xff'`,
  `08:30:00.500000`, `1 day, 2:00:00`, `2025-07-01 09:30:00+02:00`.
- **Replace**, *Whole cell value*: when a column becomes text, the warning names the value that
  isn't one of its type, in plain words. Examples: "'n' was converted to text because 'zero' isn't
  an integer", "… because '1,12345' has more digits than the column's exact decimals hold".
- **Replace**, *Whole cell value*: a column of times, time spans, binary values or no values says
  "'v' was converted to text: Replace keeps the type only of numbers, dates, date-times and
  true/false values". Before: "… because a value isn't a Decimal(precision=30, scale=4)", and "…
  isn't a Time" also when **Find** and **Replace with** were times. Categories give no warning.
- **Aggregate** and **Pivot**: messages about the type of a column have the right article: "O is an
  object column". Before: "a object column".

### Speed

- **Fill empty values** with a fixed value on 4,000 columns of 10 rows takes 0.07 to 0.19 s. 0.6.3
  took about 35 s for text, 44 s for numbers and 66 s for date-times. On 2,000 text columns it
  takes 0.10 s (0.6.3: about 9 s), and *fill down* of 4,000 columns 0.15 s (0.6.3: about 9 s).
- **Filter rows** with a condition for each of 4,000 columns of 10 rows: *equals* takes 0.13 s
  (0.6.3: about 9 s), and 0.17 s with date-times (0.6.3: about 22 s). *Contains* on 4,000
  decimal-number columns of 8 rows takes 0.17 s (0.6.3: about 9.5 s).
- **Fill empty values** and **Filter rows** in 0.6.3: every column and condition made the table's
  schema anew, and every condition read its typed value again. So the time grew with the square of
  the number of columns.
- **Filter rows**: *contains*, *starts with* and *ends with* on long tables with many decimal-number
  columns take longer than in 0.6.3, as each value gets its exact text (`17`, not `17.0`). They
  take up to about five times as long: 100,000 rows and 200 such columns 0.9 s (0.6.3: 0.2 s),
  300,000 rows and 300 columns 1.9 s (0.6.3: 0.7 s).
- **Replace** on 4,000 decimal-number columns takes about 1 s (0.6.3: about 9 s). **Clean text** on
  them takes longer than in 0.6.3, as each value gets its exact text: about 1.2 s (0.6.3: 0.25 s).
- **Import Parquet files** reads files with thousands of text columns as fast as 0.6.2 did. 4,000
  text columns take 0.05 s (0.6.3: 9 s), and 20,000 take 0.24 s (0.6.3: about 5 minutes). A
  folder of three files of 4,000 columns takes 0.12 s (0.6.3: 3.3 s).
- **Instant filters**: the step that **Add as step** makes of many time periods of a column with a
  time zone is calculated faster. On a million rows, 122 years with 5 left out take 0.07 s (0.6.3:
  0.28 s), and 5,000 separate dates 0.28 s (0.6.3: 0.74 s).
- **Instant filters**: on a million rows, **Add as step** with its check takes about 0.1 to 0.25
  seconds (600 separate months: 0.43 s; 20,000 stored values that aren't of the column's type:
  0.85 s). Formulas with long lists of values, such as the step of a filter of 20,000 texts, take
  0.83 s instead of 1.64 s.

### Tools and plugins

- (Source installs) `tools\make_big_project.py` needs the folder for the project
  (`… make_big_project.py %TEMP%\big`). Before, without one it wrote `examples\big500.tafl` into
  the Tafl folder.
- (Development) `tools\check_statuses.py` checks the statuses and messages of the tables with
  random projects and edits. It also uses **Skip the rest if a table is empty**, a parameter in a
  file name and files that change (see Development in the README).
- Plugin API, additions (it stays at version 1): `tafl.api.detection` finds numbers and dates in
  text columns as the CSV import does (`guess_decimal`, `detect_types`).
- Plugin API, `tafl.api.dtypes`: `common_type(columns)` gives the type in which Unpivot and Append
  put the values of several columns (a `CommonType` with `dtype`, `counted` and `lost`).
  `to_common_type(expr, dtype, target)` converts a column to it (with the keyword `text_bytes`,
  binary values that are all text as that text).
- Plugin API: `dtypes.stack(frames, warn=None, sources="tables")` puts frames below each other with
  that rule and its warnings, as Append and the folder imports do. `tafl.api.files.combine` has a
  new keyword, `warn`, for those warnings (without it: the same types, no message).
- Plugin API, more in `tafl.api.dtypes`: `numbers_to_datetimes(s, fmt)` and `is_digit_format(fmt)`
  read numbers as dates as Change type does. `rounded_to_whole(s, decimal)` tells which values a
  whole number keeps only rounded, and `parse_whole_numbers(s, decimal)` gives the whole numbers of
  texts and the rounded ones from one reading.
- Plugin API, `tafl.api.dtypes`: `type_word(dtype)` and `with_article(text)` give the words of
  messages. `type_label` calls lists *list*, records *record*, a plugin's own values *object* and
  categories *text*. `excel_serial_to_datetime` gives empty values for day numbers outside the
  years 1 to 9999, NaN and infinity; before, it stopped with an error.

## 0.6.3 – 2026-11-04

This version fixes wrong results and errors with unusual data: columns named `*` or like `^…$`, very long
whole numbers, nanoseconds, time zones, binary values and values of a plugin's own type. Table
statuses stay right after more kinds of edits, and more errors are plain messages.

- **Column names `*` and `^…$`**: a column named `*` (a rating, a flag or a footnote star, also one
  that **Pivot** makes from such a value), or with a name that starts with `^` and ends with `$`,
  is now taken by its own name in every step, import, export, filter and data sheet. Before, Tafl
  read such a name as all columns, or as a pattern (`^a.*$` found the column `abc`), without a
  message. **Remove columns** `*` removed every column. **Sort** and **Number rows** sorted by all
  columns or by another one. **Remove duplicates**, **Aggregate** and **Merge** compared other
  columns. **Fill empty values**, **Replace**, **Clean text** and the Excel export could write the
  values of another column into it, also into a column of lists or records. **Rename files** could
  rename the files listed in another column. Many other steps stopped with an unclear error, such
  as "IndexError: index 0 is out of bounds": the imports that detect types, **Sort** by a text
  column, **Pivot**, **Change type**, sums in **Aggregate**, **Append**, **Unpivot**, **Split
  column**, the CSV, Excel and database exports, and data sheets.
- **Import from database**: date-times, date-times with a time zone and time spans of a column
  whose name starts with `^` and ends with `$` keep their type. Before, they became text.
- A change in **Parameters** or **Connections** checks every table again, and so do **Undo** and
  **Redo** of that change: a table that reads `{Name}.csv` or a database of the connection, and
  the tables that use it, no longer keep their old status until they are selected.
- An edit followed at once by **Duplicate**, **New table**, **New table from this one** or an arrow
  on the map no longer leaves the edited table and the tables that use it with their old status.
  The same for **Run this table** just after a change of that table (for example Shift+F5 while you
  type a setting): the tables that use it, and were not in the run, show their new status too.
- A step whose table was deleted no longer uses another table whose name looks like the deleted
  table's id. Before, a table named `t3` gave its data to the step of a deleted `t3` without a
  message, and a table named *T3* got an arrow on the map. A new table no longer gets the id of a
  deleted table that a step still names. The step says that its table doesn't exist, in the window
  and in `tafl run`, and the map draws no arrow for it. In a project file that you write yourself,
  a step can name its table instead of giving its id, in any case (`customers` for *Customers*); a
  text such as `t3` is always an id.
- The project map no longer shows an error box ("There is no table …") when a table is deleted,
  or removed by **Undo**, while tables are being calculated.
- After a run that stopped with an unexpected error, the status bar no longer says "Running the
  project…". If you closed the window during that run and then clicked **Cancel** at the question
  about unsaved changes, it no longer says that the window closes.
- **Import from database** keeps every digit of long whole numbers: whole numbers of more than 15
  digits beside decimal numbers in a SQLite column, and whole numbers beyond
  9,223,372,036,854,775,807 that the database driver of a plugin gives (for example for a 128-bit
  column). They become exact decimals, or text beyond 38 digits or beside a very small decimal
  number such as `6.62607015e-34`. Before, the SQLite numbers were rounded, and a driver's value
  beyond about 1.7 × 10^38 became empty, without a message.
- **Import from database**: a column with exact decimals beside text (possible with the database
  driver of a plugin) becomes text, as other mixes do. Before, the import stopped with a technical
  error.
- **Import Parquet files** reads whole numbers of 128 bits (other programs can write them): as
  whole numbers when they fit, else as exact decimals, or as text with a warning beyond 38 digits. Before, a value beyond 9,223,372,036,854,775,807 stopped
  the step with a technical message.
- **Formulas** work on whole numbers of more than 64 bits. Before, every formula on such a column
  stopped with a technical error. A result above
  170,141,183,460,469,231,731,687,303,715,884,105,727 stops the formula with a plain message,
  instead of giving a wrong negative number.
- **Formulas**: a whole number beyond 9,223,372,036,854,775,807 that a formula gives, such as a big
  sum, keeps all its digits, as an exact decimal (up to 38 digits), and a parameter's formula keeps
  it as a whole number. Before, it became a decimal number, rounded to about 15 digits, without a
  message. A formula whose result has more than 38 digits, such as `[Total] * [Total]` on such a
  sum, stops with a plain message: write `CAST([Total] AS DOUBLE) * [Total]` for a decimal number.
  In 0.6.2, such a formula gave a rounded decimal number.
- **Aggregate** and **Pivot**: a sum of exact decimals beyond 38 digits stops the step with a plain
  message. Before, it gave a wrong number in a group, and a technical error for a total row, also
  when only a partial sum was that long.
- **Filter rows** and **Fill empty values** work on date-times with a time zone (a Parquet file can
  have them, for example in UTC). Before, the step stopped with a technical message. A typed
  date-time is the local time of the column's time zone, as the grid shows it, and `today` and
  `now` are the date and the time in that zone. A time that a clock change skips or repeats in
  that zone stops the step with a message that says so. A value that is only a date-time
  parameter, such as `{Now}` with `=NOW()` (also from `tafl run --set`), is that moment of this
  PC's clock, as in **Filter rows by formula**. A fill that would put a moment before the year 1 or
  after the year 9999 in the column's zone stops with a message.
- **Filter rows** and **Fill empty values**: a typed time or date-time keeps its nanoseconds
  (`08:30:00.000000001`) on a column that has them (Parquet files of other programs often do).
  Before, it was cut to microseconds: `2025-01-01 08:30:00` also found `08:30:00.000000001`, and a
  fill made the whole column lose its nanoseconds. A date-time before 1677 or after 2262, such as
  `31.12.9999`, is beyond nanoseconds: **Filter rows** compares it in microseconds, and a fill
  makes the column microseconds, as before. When the column has nanoseconds that this would cut,
  the fill stops and names one.
- **Filter rows** (contains, does not contain, starts with, ends with) and **Merge** (a binary key
  against a key of another type) work on binary values that are no text: such a column is used as
  hex digits (`0xFF00`), as **Join texts** writes it, and bytes that are all text stay text.
  Before, the step stopped with "invalid utf8".
- **Filter rows**: a whole number below 0 is below all values of a column of very wide unsigned
  whole numbers (UInt128, for example from a plugin). Before, "is greater than" left out the
  values from 2^127 up.
- **Fill empty values** no longer changes long whole numbers without a message. A fixed value with
  decimal places, or a whole number too big for the column's type, stops the step when decimal
  numbers would change the column's numbers or the typed number, and the message names a number
  that would change (9223372036854775807 would become 9223372036854775808; a typed
  `1234567890123456.78` would become `1234567890123456.8`). Before, the column became decimal
  numbers, and a fill with `12345678901234567891` wrote `12345678901234567168`.
  **Change type** to a decimal number now warns about every rounded whole number of 128 bits.
  Before, it stopped with a technical message for unsigned ones from 2^127 up, and it said nothing
  about the highest signed ones.
- **Fill empty values**: a number below 0 in a column of unsigned whole numbers that holds values
  too big for a column with numbers below 0 now says so, and names the highest number the column
  could hold. Before, the step stopped with a technical message.
- **Instant filters**: **Add as step** of a filter by week keeps the same rows for years before
  1000: the week of 1 January 0001 is now `0001-W01`, as the step writes it. Before, the step kept
  no row. A filter by week that 0.6.2 saved for such a year keeps its rows.
- A column of a plugin's own values has no filter in the menus of the grid or in **+ Filter**,
  because such values can't be compared. Before, **Show only rows where …** hid all rows and the
  project couldn't be saved, or an error came up. A filter made where the column holds texts is
  not used where it holds such values.
- **Grid**: a value of a plugin's own type that has no text shows "(no text)", and Ctrl+C copies
  that. Before, an error box came. Ctrl+C puts category values, and values of a plugin's own type,
  that have a tab or a line break in quotes, as it does with texts, so that Excel keeps each one in
  one cell.
- **Step settings**: a whole number that is too big for its field, from a project file written by
  hand (above 2,000,000,000 in a number field, or beyond 9,223,372,036,854,775,807 in any setting,
  also in a choice such as **Delimiter** or in a row of a list), shows and stays until you change
  it, also when another setting of the step changes. In a choice, the step says that the number is
  not one of its options. Before, an error box came, the change was lost, or the number became
  2,000,000,000 or `-1` without a message.
- **Import CSV / text files**: with the delimiter **Detect automatically**, a file whose first
  column name has a line break in quotes (a header cell of two lines) is read. Before, it said
  `could not parse`, or it read the file as one column. A quoted value that holds a line end
  converted twice (`\r\r\n`) stays as it is when no line end outside quotes was converted twice,
  for example in a file that Tafl or a data sheet writes. Before, it lost a `\r`. A file with such
  line ends outside quotes is read
  with normal line ends, as before, also when only some rows have them (for example after a
  header written with other line ends).
- **Export to Excel** writes values of a plugin's own type as text. Before, such a column stopped
  the export with a technical error. A list or record whose text is longer than a cell holds is
  cut with the same warning as a long text; before, it was cut without one.
- Plugins: `col(name)`, `cols(names)` and `selector(names)` from `tafl.api` take columns by their
  exact names. Use them for the columns that settings or the data name, instead of `pl.col(name)`
  or names as text (see **Writing a plugin** in the README). Import them by name
  (`from tafl.api import P, action, col`): `from tafl.api import *` leaves them out, so that it
  doesn't replace Polars' own `col`. The functions of `tafl.api.dtypes` work on a Series of any
  name, also one named like `^a.*$`.
- Plugin API, more additions (it stays at version 1): a text setting that is only a date-time
  parameter is a `tafl.api.parameters.DateTimeText`, a text that has the value too (`.value`).
  `tafl.api.parameters.fill_setting(text, values)` fills in a text setting as a step gets it, and
  `tafl.api.expressions.moment` reads a date-time of this PC's clock as formulas do.
  `tafl.api.dtypes.bytes_are_text(values)` says whether binary values are all text, and
  `tafl.api.dtypes.parse_datetimes` has a new keyword, `time_unit`.

## 0.6.2 – 2026-11-03

- A table that uses a changed table no longer keeps its old status when Tafl finishes checking the
  other tables just after a change: for example a table turned off or deleted while **Reload data**
  or the **Problems** filter still checks the other tables, or an **Undo** or **Redo** during a
  calculation.
- **Add as step** in the filter pane keeps the same rows as the filter: for decimal numbers with
  many digits (a value such as `0.9931027217047139` found no row), for very small exact decimals,
  and for number ranges on a column of 32-bit decimal numbers or of very wide exact decimals (the
  step stopped).
- **Filter rows**: a typed number that is no whole number of the column, such as
  `9223372036854775808` on a whole-number column, keeps all its digits: `=` found the values near
  it.
- **Aggregate**: **Join texts** works on time spans, and on binary values that are no text (as hex
  digits), where the step stopped.
- A formula can't use `setseed`: it fixed the random numbers of the projects opened after it.
- A project file with half of a character in it (a lone surrogate such as `\ud800`, which
  another program can write) opens with `�` in its place, and can be saved again. Before, a save
  stopped with a message about surrogates. Two names or settings that differ only in such halves
  become the same.

## 0.6.1 – 2026-11-02

A project from somewhere else is now read first and trusted after that. The rest is fixes: text
stays exactly as it is in Excel files and in the window, SQLite imports only read, and runs need
less memory.

- **Protected view**: a project file that Tafl doesn't know opens so that you can read all its
  tables, steps and settings, the map and the Find panel, but nothing is calculated, no path is
  looked at and no database is opened. A bar at the top of the window says so. **Trust this
  project** in the bar makes the project work as always, and a run asks first. The demo opens this
  way too: click the button once.
  - Tafl knows a file by its content and its folder, in a list in the settings of this computer. A
    file that was changed elsewhere or moved to another folder asks again, and a project that is
    saved in protected view stays protected.
  - New projects are trusted, and a file you save from a trusted project is known.
  - The projects in **File → Open recent** count as known once, when this version starts for the
    first time.
  - `tafl run` and `tafl show` work as before: you start them on purpose.
  - The file dialog of a path setting starts in the project folder, not at the path.
  - "Projects from other people" in chapter 3 of the user guide says what trust means, and what it
    doesn't: a SQL Server query that commits by itself keeps its changes, and a rollback can't undo
    that.
- **The window can no longer hang during a calculation**: Python's clean-up of old objects could
  run on a calculation thread and wait for the window, while the window waited for it. It now runs
  on the window's thread only.
- **The project map can no longer lock the window**: at some window sizes the automatic fit and the
  scroll bars pushed each other without end.
- **A project that you open during a calculation or a run** no longer gets results of the project
  before, and the Run results keep the names of the tables of their own project.
- **A run always reads a database again.** After Stop, after a run that failed, or in a project
  opened in the same window, a run could take the rows of the read before from memory: its export
  then held old data, with no error. A project that you open again shows the new data too.
- **Run this table** is off during a run: it ended the run without a word, and the rest of the
  run didn't happen.
- A table that you change during a run is calculated again after the run, so that it keeps no
  status of the run. A filter, a note or a place on the map is no such change.
- **Reload data** during a run stays in force: at the end of the run, no table goes back to the
  older data of the run.
- After Stop, after a run that failed, and after a run of a project that is closed by then, the
  window no longer keeps an extra copy of the data of that run. Only the cache keeps it, within
  its limit.
- A table that you change just before you click another table no longer keeps its old status.
- **Excel export: text stays text**, exactly as it is, in the cells and in the column names, in a
  new file, a replaced file, a replaced or added sheet and a workbook with macros. No text becomes
  a formula or a link any more, and a text with special characters can't move other values or
  damage the file.
  - **A column of web addresses is no longer clickable in the file.** In return, no address is
    lost: very long addresses, and addresses in a table with very many of them, left empty cells,
    and `mailto:` and `file:` lost their prefix.
- **Excel export**: column names that differ only in upper and lower case, such as `Name` and
  `NAME`, now stop the export with a message, before it touches a file. An Excel table can't hold
  them: the step said it had written the rows, the cells were not written, and **Replace only this
  sheet** lost the old sheet. Control characters in column names no longer damage the file.
- **Replace only this sheet**: a workbook with very big drawings or charts no longer causes a long
  wait that nothing could stop, and a workbook with a part of 2 GiB or more works.
- **The window shows names and values as plain text**: in labels, tooltips and message boxes, a
  text from a project or a data file is never read as HTML. Normal text looks as it did, with its
  `&`, `<`, quotes and line breaks. Ctrl+C in a message box copies the text as it reads. A tooltip
  stops after 12 lines with "…", and the tooltip of a cell or an error after 40.
- **SQLite imports only read**, in the window and in a run, and so does **Test connection**.
  - A file that a program left unfinished stays as it is, and the message says how to repair it.
  - A WAL database is read with its `-wal` file, which stays as it is. SQLite can put its small
    `-shm` and `-wal` files beside a WAL database to read it.
  - A query that changes data stops with a message, and so do `ATTACH` and a PRAGMA that does more
    than read. Plain reads, such as `PRAGMA table_info`, work. An `ATTACH` in an import used to
    work in a run: put such work into a **Run SQL command**.
- **SQL Server connections**: a value in **Server** or **Database** can't add anything to the
  connection. A **Server** with `;`, `=`, `{`, `}` or a control character stops with a plain
  message. `.\SQLEXPRESS`, `host,1433` and `host\instance` work as before. Write a **Database** name
  as it is, without braces.
- **Stop and low memory now end a database import** between its rows: a read no longer goes on
  until the last row. On SQLite, Stop also ends a query or a **Run SQL command** that gives no
  row for a long time (the command is rolled back). SQL Server can stop a query only when rows
  arrive. When memory runs out in a step, the step says so in plain words.
- **Formulas** are read exactly as DuckDB reads them, and DuckDB confirms each formula just before
  it runs: it must be one `SELECT`. What one project's formula does can't reach the next project.
  A formula can't read DuckDB's settings or run a text as a query any more. Each formula takes about
  1 ms longer.
- **Formulas need less memory**: DuckDB gets only the columns a formula uses (a formula on one
  column of a table of 2 million rows, 30 columns and 200 parts took 646 MB and now takes 207 MB),
  and a calculated column keeps room for its own rows only.
- **`tafl run` needs less memory on long tables**: a step lets go of its data once the next step
  has run, and only the last step of a table keeps it. The window keeps its results as before.
- **Filter rows**: time columns work, with values like `08:30`, in all operators; text that is no
  time gives a clear message. **Is one of** on a whole-number column leaves out values that the
  column can't hold, such as `1,5`, instead of stopping. **Fill empty values** takes times too: a
  fixed value for a time column must now be a time. Very big whole numbers keep all their digits in
  both steps. A column of time spans says that a typed value can't be used with it.
- **Merge**: a full join on several keys works with any suffix, also an empty one.
- **Import from a database**: a SQLite column with a number or a text beside a binary value
  becomes text, with the binary value as hex digits (`0x0102FF`). The number 5 became five zero
  bytes, with no error, and other mixes stopped the import.
- A cell of binary data shows its first 500 bytes, and a list or a record its first 500 characters:
  one big cell made the grid wait at each paint. Ctrl+C still copies the whole value.
- **Show all** on the project map shows all of a big project also right after it opens, down to
  the smallest zoom (5 %). It stayed at 30 %. After Show all, the map keeps all of the project in
  view when the window changes size or groups open and close, until you zoom or move the map or
  a box.
- **Import CSV / text files**: the message on decimals names only columns that became numbers. A
  file with very long runs of line ends no longer causes a long wait.
- A file with thousands of equal column names no longer takes minutes.
- **Filter pane**: a filter that a project file holds in a wrong form counts as not set, and is no
  error on each refresh. A filter on a column of lists or records says that such a column can't be
  filtered. A value with more decimal places than an exact decimal column has is left out: `1.555`
  found the rows with `1.56`. A filter on a column of binary values can be saved, and **Add as
  step** keeps the same rows. A table shows 100 filters at most: more from a project file apply
  and stay in the file, and a line under the cards counts them.
- A project that can't be saved says so, and the window stays open with your work.
- A project file with data nested too deeply is refused when it opens, as a damaged file. A map
  position that is not a finite number counts as not set.
- A project file written by hand with thousands of steps without an id, or a formula of thousands of
  lines, no longer blocks the window for minutes. A step with more than 1,000 rows in a list shows
  their number in place of the rows, and keeps them. The settings of a step with thousands of columns
  or tables fill faster, and the colors of a formula with emoji no longer slow down.
- A `PIVOT` in a formula needs its values (`ON [Column] IN (...)`), and says so.
- The report after a program that ended without a message keeps each name on one line, and it says
  when a step asked for more memory at once than was free.
- Plugins: `ctx.database` has a keyword `read_only` (a connector can override `connect_read_only`;
  one that doesn't gets a normal connection, so plugins work as before). `ctx.check_memory` is
  new for plugins that read in batches. `Database.read`, `Database.read_table` and
  `frame_from_cursor` take an optional `between` (a `Database` subclass that overrides `read` or
  `read_table` must take it too), and `Database.run_script` runs a command with the error
  handling of the other methods. `tafl.api.xlsx` has `write_frame`, `cell_text` and
  `escaped`, for writing text as text.
- The user guide: a warning at the CSV export (a file for people goes to Excel, CSV goes to
  programs), a known limit in chapter 10 (a small, unusual file can end the program, and an unsaved
  sheet is then lost), and features it didn't explain yet: the search and sort of the filter pane,
  the menus of the map, of a group in the Tables panel and of a sheet cell, `tafl --version`, the
  exit codes of `tafl show`, and more.

## 0.6.0 – 2026-10-31

The data sheet: a simple way to bring data that is not in a file into a project. Chapter 10 of the
user guide, "Data sheets", describes it; the chapters after it moved up by one number.

- **Data sheet** (**+ New table → Paste from clipboard** or **Empty sheet**, also on the map):
  copy data anywhere with Ctrl+C, in a spreadsheet program, an ERP system, a web page or a mail, and paste
  it into a sheet. A sheet is a window of its own, so the map stays in view beside it. It has rows
  and named columns; the first row can be the column names. You can type into cells, paste more
  data, fill a selection with a value, and add and delete rows and columns, with an undo of its
  own. It is no spreadsheet program: no formulas, no cell formats, no calculations. Those are
  steps of the table.
- Pasting reads the plain text of the clipboard, which is the same for every program: at tabs
  first, otherwise at the separator that makes the biggest table, also with a title, a greeting or
  a closing line around it. Quoted cells with line breaks, empty rows and cells at the end, and a
  single column of values are fine. A list with decimal commas (`1,50`, `12,5 %`) stays one
  column. A list in a frame of `|`, as in a list from an ERP system or a Markdown table, loses the frame and its
  ruler lines. When the text was split at semicolons, commas or `|`, **Paste as one column** takes
  the lines as they are.
- **Add as table** asks for the file name, the format (`.xlsx` by default; CSV, TXT or Parquet)
  and the folder, writes the file with the old file kept until the new one is complete, and adds
  a normal table with one import of that file. It works on the map, in groups, merges, runs and
  the Find panel like every other table. The data stays in that file: none of it goes into the
  project file or the undo of the project. Undo removes the table; the file stays. Rows
  at the end without a value, and columns at the right with no value and no name of their own,
  stay out of the file.
- **Pasted data stays text**: every column is text, exactly as pasted (`00123`, `1,50`,
  `27.02.2026`, `1E5`), and the import step reads the file back exactly as the sheet shows it.
  Tafl doesn't guess: *Change type / format* converts a column.
- **Edit in sheet**, a button on the import step of a table made by a sheet, opens the file in a
  sheet: the data at the first step, never the result of later steps. **Save** writes the file
  back, and the tables that read it are calculated again. Other files have no button: an edit
  could lose their cell formats and formulas. When the file was changed or removed outside Tafl,
  Tafl says so before it opens or overwrites the file.
- A new sheet is a draft: Tafl asks before it closes the sheet or the app. Its data is only in
  that window, so a crash loses it.
- A sheet holds at most 40,000,000 cells and 16,384 columns. 1,000,000 rows of 20 columns work;
  written as `.xlsx`, they take about 2 minutes, and about 2.6 GB of memory to read, and the dialog
  says so. CSV and Parquet take seconds.
- **Import Excel files**: a step made by a sheet keeps cells of only spaces and rows without a
  value, and every column name, so that it shows exactly what the sheet shows. All other imports
  read as before.
- **Import Parquet files**: a `[` in a file or folder name is part of the name. It was read as a
  pattern, so the import failed, or read a file with a similar name.
- Projects with such tables open in 0.5.0 as well: the table is a normal table without the button,
  and only an `.xlsx` file, or a Parquet file with `[` in its path, reads differently there (the
  cases above).
- Paths: a file in a folder whose name starts with `~`, or with a `%` in its name, below the folder
  of the project, stays valid after Save as. The `~` was read as the home folder there, and with
  a `%` the import failed, or a run wrote to the same place below the new folder.
- Closing: when the run ended while the question about closing was open, **Wait** did not close
  the window, and the next run did.
- Plugins: `tafl.api.files` has `detect_delimiter` and `count_outside_quotes` (they moved there
  from the CSV import), `ONE_COLUMN`, `SHEET_KEY`, `sheet_marked` and `in_folder`.
- Memory: Tafl gives the memory of tables that are gone back to Windows at once, instead of
  keeping it for later use. Very big tables can take a little longer to read.
- Undo and Redo also calculate the tables they changed that are not selected, and the tables that
  use them: such a table could show an old status until it was selected.
- **Pivot** needs far less memory with many new columns and few rows in the result: 1,000 new
  columns over 12 row keys took about 5.6 GB on a PC with 16 threads, and could stop the app on a
  PC short of memory. The new columns are now made 32 at a time, and the result is the same.
- `tafl run` needs less memory with many tables: the data of a table goes as soon as no later
  table uses it. What a table imported stays until the end of the run, for the tables that import
  the same. A test project of 14 tables with 1,000,000 rows each needs 1.6 GB instead of 2.6 GB.
- When memory runs out, Tafl says so:
  - A step doesn't start with less than 0.5 GB of memory free, even after Tafl has let go of its
    stored results. It fails with a normal error that says how much is free, and calculates again
    like any other step.
  - On Windows, `tafl run` does its work in a second process. If that ends without an error message, the run says at
    which step it stopped, on the screen and in `%LOCALAPPDATA%\Tafl\tafl.log`, and ends with the
    new exit code 3.
    In the Task Manager a run now shows two `tafl.exe`.
  - If the window closes without an error message during a calculation, the next start says at which step.

## 0.5.0 – 2026-10-28

Four new steps: Check data, Pivot, Unpivot and Split column. The user guide describes them in
chapter 4, "Actions".

- **Check data** (under Rows): checks the number of rows at this step (at least, at most,
  exactly or between two numbers) and, when a check fails, either stops the table or only warns.
  *Stop the table* is an error like any other: the steps after it, with the table's exports and
  commands, don't run, the tables that use it get the error too, and a run fails (exit code 1).
  *Only warn* shows a warning on the step and in Run results, and the data goes on. The data
  itself never changes. A new step starts with "at least 1 row" and *Stop the table*.
- **Pivot** (under Columns): turns the values of one column into columns, like an Excel pivot
  table without totals: one row for each combination of the row keys, one column for each value,
  and in each cell the Sum (the default), Count, Average, Minimum, Maximum, First or Last value of
  the rows that meet there. Cells without rows stay empty. The new columns are sorted or come in
  the order the values first appear, all empty values go into one column "(empty)", and there are
  at most 1,000 of them (and at most 50,000,000 cells).
- **Unpivot** (under Columns): turns columns into rows, the opposite of Pivot. The chosen
  columns, or all columns except the chosen ones, become a column with their names and a column
  with their values; empty values can be left out. Whole and decimal numbers become decimal
  numbers, whole numbers and exact decimals exact decimals, and dates and date-times date-times,
  when every value stays as it is; other mixes, also decimal numbers with exact decimals, become
  text, and the step says so, so that no value is changed without notice. The result has at most
  250,000,000 cells (rows × columns).
- **Split column** (under Text): splits text at a separator (comma, semicolon, space, tab, line
  break or any other text) into new columns ("Müller, Hans" into Last name and First name; the
  last column gets the rest of the text as it is) or into rows ("A;B;C" into three rows, with the
  other columns repeated).
- Projects with these steps need this version: 0.4.0 shows them as unknown actions.
- **Run results** show warnings without a click: a step with a warning is orange and open, the
  table says "ok, 1 warning", the first line counts the warnings, and the status bar says "Run
  finished with warnings". A double-click on a line goes to its table or step and no longer
  opens or closes the line (the arrow in front of it does).
- **Aggregate**: a *Sum* of whole numbers beyond 9,223,372,036,854,775,807, or of durations
  beyond 292 years (106,751 days; Parquet files often keep durations in nanoseconds), stops the
  step with a message instead of giving a wrong number, and *Minimum* and *Maximum* of lists and
  records stop with a message instead of giving empty values. *Pivot* does the same.
- The list of steps writes wide tables as "10,000 × 1,001".
- In a list of settings, a field that no row shows has no column heading (e.g. *and* of Check
  data's *between*), and number fields are as wide as their number, without arrows (the mouse
  wheel and the Up and Down keys still change them), so that a row fits a narrow settings panel.
- Plugins: `tafl.api.dtypes.text_expr(expr, dtype)` writes the values of any column as text that
  is the same on every PC (as Pivot names its columns): 2 and not 2.0, every digit that tells a
  decimal number apart and no exponent, dates as 2025-12-31.

## 0.4.0 – 2026-10-25

A Find panel that lists what a project reads and writes and finds any step by its texts, marks
for imports and exports on the project map with a highlight of what a table uses and what uses
it, and a merge that says how many rows matched.

- **Find panel** (**Find** in the toolbar, Ctrl+Shift+F, **View → Find panel**): a panel beside
  the tables view and the map. With an empty search it lists every import, export and command,
  each with the file, folder or sheet, or the connection and database table, that it reads or
  writes. A search finds steps by the names of their table, group and action, their summaries
  and notes, and every text setting: files, SQL, formulas, conditions, column names, connections
  and parameters; all words must match. Filters show the steps with problems, those turned off,
  those changed since the project was opened, and those that use a parameter. The results can be
  grouped by kind, by table, or by place (folder or connection, then file or database table). A
  click selects the step in the current view; Enter in the results or a double-click also puts
  the cursor into the setting that matched. Enter in the search field goes to the next result,
  and F3 and Shift+F3 go to the next and previous result from anywhere.
- Project map: the rows of imports are marked **in**, those of exports and commands **out**, and
  a collapsed group counts them ("3 in · 2 out").
- Project map: H (or **Uses / used by** above the map, or a box's right-click menu) shows the
  tables the selected table uses, directly or through others, and the tables that use it, each
  in a color of its own; the other tables dim. H or Esc ends it.
- Merge with another table says how many rows matched, with up to three keys of the rows without
  a match: "152 of 156 rows matched, 4 without a match: 09999". Each merge type says it in its
  own words, e.g. how many rows an inner join left out.
- The box at the top of the step settings shows what a step reported, such as the merge's
  message or what an import detected. Before, these messages were only in Run results.
- Plugins: `endpoints=` in `action(...)` tells the Find panel what a step reads and writes
  (`Endpoint`, `file_endpoint` and `source_endpoints` in `tafl.api`). Without it, the action's
  file, folder and connection settings count, and an import built with `source_params` gets the
  endpoints of `source_endpoints`, so plugins keep working as they are.
- Fixes: on the project map, a step turned on or off shows it at once (a dashed arrow, a pale
  row), and a new summary is on its row at once. What is typed into a setting stays with its
  step when another step is selected before the field is left. Undo and Redo in the toolbar or
  the Edit menu apply what is typed into a setting or a note first, as Save and Run do, and Undo
  takes back just that typing; before, the setting's values were written into the step selected
  by the undo, and Redo was lost. A merge with the same row in
  **Match rows where** twice, or with one column of the other table for two columns of this
  table, works instead of stopping with an error. So does a full join of a date, date-time, time
  or true/false key with a text key, and a merge on two time spans of different units; keys that
  can't be compared at all, such as a duration and a text, stop with a message that says so and
  what to do. A time compared with a text keeps its fractions of a second: 08:00:00.5 no longer
  matches "08:00:00". A column added by a merge no longer stops the step when its new name
  ("City (2)") is the name of the other table's key column: it gets the next one. A full join that uses only the first matching row adds
  every row of the other table without a match, also those with an empty or a repeated key. Undo
  of a connection rename brings back the old name in the steps that use the connection. When the
  key columns of a database export don't identify the rows, the message names the same key value
  every time: the first one in the order of the rows that occurs more than once, and a key column
  may be named "len". Undo after saving
  the project in another folder brings back file paths that still point to the same files.

## 0.3.1 – 2026-10-23

- A user guide with pictures of the window: [docs/guide.md](https://github.com/xv8mna/tafl/blob/main/docs/guide.md),
  `Guide.html` in the download and **Help → User guide**.
- On the project map, Esc in the search field ends the search, as it does on the map.
- The help of "When there are no files" says which columns an empty table has.

## 0.3.0 – 2026-10-21

Options for days without data: a folder import can go on without files, a new step skips the
rest of a table when it is empty, and every export can leave out an empty table. Also many
fixes, among them safer exports and file commands, SQL Server updates and upserts that store
every value as it is, and text sorted as in Excel.

Old projects mostly work as before, and the new options start with the old behaviour. But some
fixes give other results, and a step of an old project can then fail, e.g. a formula that took
amounts in a CSV file for text: "Results that change" lists these changes. Once a project is
saved by 0.3.0, 0.2.0 can't calculate its file imports, file exports, database exports and the
commands *Copy*, *Move* and *Delete files* any more (they say they were saved by a newer
version), nor the new step *Skip the rest if a table is empty* (an unknown action there).

### Days without data

- Folder imports (CSV, Excel, Parquet) have the choice **When there are no files**: stop with
  an error (as before), continue with an empty table (with a warning; it has only the File and
  Path columns), or skip the rest of the table. A folder that doesn't exist is still an error.
- New step **Skip the rest if a table is empty** (under Rows): when this table, or another one,
  has no rows, the steps after it are skipped, e.g. the exports. That is not an error: the run
  succeeds, and the table's result is the data at this step.
- A step that uses a table which skipped its rest and has no rows (*Start from*, *Merge*,
  *Append*, …) doesn't run, and the rest of its table is skipped too: tables that start from an
  import on a day without files skip their exports as well.
- Every export (CSV, Excel, database) has the option **Don't export an empty table** (off by
  default): the file or the database table is left as it is, and the step says "Not exported:
  the table is empty".
- Skipped steps show as *skipped* with the reason: in the steps, settings and data panels, in
  Run results ("ok, rest skipped: …"), on the map (dimmed, and "rest skipped" on the box) and on
  the command line.
- The README's daily-exports example uses them: on a day without files, the exports and the
  Move files step are skipped, and the table has no error, also right after a run that emptied
  the inbox. Before, the table showed an error after every run, and a run without files failed.
  Its Move files step takes all files the import read (**Which files**, see File commands), also
  those without rows.

### Exports

- CSV and Excel exports, also "Replace only this sheet", write the new file next to the old one
  and replace it only when it is complete. Before, a failed export, a run that was ended or two
  runs at once could leave a broken or half-written file. The next export of a file deletes the
  `~$…` file that a run on the same computer left when it was ended in the Task Manager (and a
  later run its folders in `%TEMP%`).
  In a folder where no new files can be created, the file is written over directly, with a
  warning. A hidden file stays hidden.
- Plain messages when the file is open in another program, is read-only, or the folder can't be
  written or created, and for names that can't be file names (`con.csv`, `?`, more than 255
  characters). Before, some of these were raw system errors, or named the wrong cause.
- Binary values (e.g. from `varbinary` or SQLite BLOB columns) are written as hex text,
  `0x0102FF`. Before, the CSV and Excel exports failed.
- CSV: decimal numbers are written with at most 15 significant digits, as Excel shows and saves
  them (0.37 * 3 gives 1,11, not 1,1099999999999999); whole numbers and exact decimals keep all
  their digits. Infinite and not-a-number values are written as empty, as in Excel; times as
  hh:mm:ss. A table with rows but no columns gives an empty file (it stopped with a raw error).
- Excel: texts longer than 32,767 characters are cut with a warning; a table with more rows or
  columns than a sheet holds stops with a plain message. Decimal columns get the number format.
  A table without columns (e.g. a folder import without files and without its File column) gives
  an empty sheet, as the CSV export gives an empty file; before, it stopped the export.
- Excel: the help of "If the file exists" describes both choices. A sheet name can't start or
  end with `'` (Excel doesn't allow it), and the log names the sheet as the workbook has it.
- The logs say "Wrote 1 row".

### Databases

- SQL Server: *Update*, *Upsert*, and *Replace* or *Delete the rows with the same key values*
  store values as *Add the rows* does, and keys compare as the table's own columns do (their
  types and collations). Before, texts of more than 255 characters failed, fractions of a second
  were cut (date-time keys could hit the wrong rows), and characters outside the Windows code
  page became "?" (keys like 'Łódź' found no row). Keys of every type find the rows that *Add*
  stored, e.g. `datetime`, `datetime2(0)`, `time`, `varchar` and `varbinary` keys and long
  texts.
- SQL Server: values are stored as their columns hold them, in every mode: fractions of a second
  are cut to the column's digits (*Add* into `time(n)` and `date` columns works now), decimals
  are rounded to the column's decimal places as SQL Server rounds them (1.005 is 1.01) and keep
  all 38 digits (more than 28 were rounded), and spaces at the end of a text that don't fit are
  cut. Texts for `char` and `varchar` columns get the characters of the column's collation, also
  with *Add*: Łódź stays Łódź in a Polish or UTF-8 column (it became Lódz). *Update* and
  *Upsert* refuse keys that are equal as the column holds them (08:00:01.2 and 08:00:01.7 in a
  `datetime2(0)`).
- SQL Server: date-times with a time zone are written in that zone's local time, without the
  zone, as SQLite and the Excel export do. Before, they were written in UTC. A `datetimeoffset`
  column gets the zone's offset with them, and the offset of this PC's time zone for a date-time
  without a zone, in every mode (*Update* and *Upsert* wrote +00:00).
- SQL Server imports keep the digits of `numeric` and `decimal` columns: whole numbers of 19 or
  more digits and decimals of more than 15 digits were decimal numbers, so different IDs could
  become equal.
- SQLite writes each date-time the same way in every export, whole seconds without `.000000`.
  Before, the other values of the export decided, so keys could miss their rows.
- SQLite exports exact decimals (e.g. from Parquet or SQL Server): a number column gets them as
  numbers, a text column with all their digits; new tables get `INTEGER`, `REAL` or `TEXT`,
  whichever keeps their digits. Before, such an export failed.
- SQL Server: Windows' own driver "SQL Server" is no longer chosen by itself, as it reads dates
  and times as text. Without ODBC Driver 18 or 17, the message says what to install; the old
  driver still works when it is entered in the connection. A driver that isn't installed gets
  a list of the ones that are.
- SQL Server: importing a whole table reads `sql_variant`, `geography`, `geometry` and
  `hierarchyid` columns as text. In a query, the message names the column and shows the `CAST`
  to write. Before, the import failed with a driver message.
- SQL Server error messages are shorter: each message once, without the driver's prefixes and
  error numbers. The same error for many rows (e.g. duplicate keys) is shown once, with how many
  more there are, and it keeps the duplicate key value.
- Export to database: "Created table" shows only when the export worked. SQL Server: a `#temp`
  table as the target is refused (it would disappear); an infinite number is refused with a
  hint; a text too long for its column names the column and an example; new tables get
  `DECIMAL(p, s)` for decimal columns, and text columns count an emoji as two characters, as
  SQL Server does.
- Run SQL command: `GO 3` runs the batch three times, and a comment may follow `GO`. The log
  says "1 row changed".
- SQLite: an import's `ATTACH` works only when the project is run (while a project is only
  looked at, it could create a file). `BEGIN`, `COMMIT` and `ROLLBACK` in a command are refused
  with a plain message: the command runs in one transaction.

### Imports

- CSV: values like 1.000 or 12.000 (thousands with a point) are no longer read as decimals,
  which also left real decimal-comma columns as text. They follow the other numbers of their
  column (0.500 or 2,5 shows the separator), else those of the files; without any, they are
  thousands in files with semicolons. The log names the decimal separator of the files and
  the columns that have the other one.
- CSV: a file whose first line has no delimiter is one column, so values like 1.234,50 keep
  their comma (they were split at it); line ends converted twice (`\r\r\n`) count as one.
- CSV: amounts like 1.234,50 €, € 5 or 123,45- and percentages like 12,5% (read as 0.125)
  become numbers when every value of the column is one. Spaces between digits count only there,
  as thousands separators (1 234,50 €): phone numbers, card numbers or 2025 01 31 stay text.
- CSV: warnings for characters that don't fit the chosen encoding, and for rows with more
  values than the first row (the extra values are left out). With "Detect automatically", a
  UTF-8 file with a few wrong bytes is read as UTF-8, with a warning.
- "Detect numbers and dates" (CSV and database imports) keeps whole numbers of up to 19 digits
  exactly, also with thousands separators; a column with longer ones stays text, with a warning.
  Before, 19-digit IDs became decimal numbers, so different IDs could become equal.
- Excel: cells with only a time become times; a header row below the data gives a warning; the
  line fastexcel printed on the console is gone. The help explains merged cells and formulas
  without saved results.
- Parquet: decimals without decimal places become whole numbers when every value fits; other
  decimals keep all their digits, as before. Files with decimals of more than 38 digits can be
  read (before, they couldn't): values too long to be kept exactly become text, with a warning.
- CSV, Excel and Parquet: a file that another program has open without letting others read it
  says so ("… is open in another program"). Before, it was a raw system error.
- CSV with the decimal separator *Comma* chosen: 0.500 stays text (it was 500); thousands
  separators come after 1 to 3 digits that don't start with 0, in *Change type* too.

### Steps

- *Sort* orders text as Excel does: upper and lower case count the same, ä, é … sort with their
  base letter, ß like ss; equal values keep their order. *Number rows* uses the same order.
  Before, capitals came before small letters, and umlauts after z.
- Dates with two-digit years are read as in Excel: 00–29 are 2000–2029, 30–99 are 1930–1999,
  also with a time (31.12.25 08:30). Before, *Change type* without a format, and typed values in
  *Filter rows*, *Replace* and *Fill*, read 31.12.25 as the year 25.
- *Change type* → Whole number keeps all digits (before, values beyond 2^53 changed, and the
  largest became empty); → Decimal number says which values were rounded; Binary → Text gives
  hex, `0x0102FF`.
- *Change type*, numbers → text: formats with `%`, with text before or after the digits
  (`#,##0.00 €`, `"No. "0`) and with sections for positive and negative numbers and zero.
  Formats it can't write (e.g. `0.00E+00`) stop with a message instead of giving wrong text.
  Month and day names are English, as the help now says.
- Columns of exact decimals (e.g. from Parquet): *Filter rows* and *Replace* with typed values
  and *Fill* keep every digit, *Change type* → Text writes them all, and → Decimal number says
  which values were rounded. The grid shows them with all their digits and the PC's decimal
  separator.
- *Merge*: keys of different types are compared without changing this table's key column. Only
  a full join whose other table has keys that don't fit its type (2.5 for whole numbers) gives
  it a type that fits both. Whole numbers and exact decimals of different types are compared
  with all their digits.
- *Replace*: an invalid regular expression says why. *Aggregate*: "Sum needs a number column;
  Status is text"; average and median also take dates.
- `UPPER` in formulas writes ß as SS, like *Clean text* (GRÖSSE, not GRÖẞE).

### File commands

- *Copy*, *Move* and *Delete files* have the new setting **Which files**: *Listed in a column*
  (as before), or *All files this table's import read*: every file the table's folder import
  read, also files with only a header row or whose rows a filter left out (of Excel workbooks,
  those of which it read a sheet). In a table without a folder import, the step shows a warning
  while the project is edited, and a run stops it with a message.
- A file command that is stopped part-way (Stop, or Ctrl+C on the command line) says how many
  files it had copied, moved, renamed or deleted, in Run results and on the command line.
- *Copy*, *Move*, *Rename* and *Delete files* check all files before they change the first
  one: a missing file, a name that Windows doesn't allow (`..`, `:`, `CON`, more than 255
  characters, …), a read-only file to replace or to delete for good, or a folder where a file
  belongs stops the step with nothing changed. When Windows fails part-way, the message says
  how many files were done.
- Each file is copied or moved completely or not at all, also when the run is stopped: a move to
  another drive deletes the file only when its copy has the new name, and a file it replaces is
  kept until then. Before, a file open in another program could leave a copy behind, and
  *Replace it* could lose the old file. Only *Copy files* with *Replace it*, in a folder where no
  new files can be created, writes over the old file directly, with a warning, as exports do.
  Messages name the file that is open in another program or read-only, or the folder where no
  files can be created.
- Two listed files that would get the same name (e.g. `b.csv` from two date folders, moved
  into one folder): *Keep both* numbers them, *Replace it* and *Stop with an error* stop the
  step and name both. Before, *Replace it* deleted the file moved a moment before.
- *Replace it* never replaces a file the step has just written, or one of its own files.
- *Rename*: a file that already has its new name stays as it is (before, it became
  `name (2)` or stopped the run); a new name that differs only in upper or lower case renames
  the file.
- Plain messages for copying into a "folder" that is a file, and for *Create folder* and
  *Delete files* when a file or folder is in the way.

### The app

- A step just added is *incomplete* until its settings are filled in (grey-blue), not an error:
  the table isn't red, and the data panel shows the data going into the step. A run still
  counts it as an error. Its summary shows `?` for what is missing ("Keep rows where ?").
  Tables that use its table are *waiting* (grey-blue), not red.
- The status of the other tables follows changes, also Undo: tables that use a changed table
  are calculated again in the background, and **Reload data** calculates every table again.
  Before, a table could stay red until it was selected.
- Long texts above the data (a step's summary, a skip reason with a path) end with "…" and
  never make the window wider; the window can be made much narrower.
- **Stop** says "Stopping after the current step…", and a stopped run says so in the status bar
  and in Run results, which list the tables and steps that ran before the stop. A formula that
  is running stops at once (before, Stop waited for it).
  Closing the window during a run asks whether to wait or to stop.
- Ctrl+A and Ctrl+C on a big grid no longer freeze the window: up to 2,000,000 cells are
  copied (many in the background), more are refused with a message.
- *Aggregate* and other settings with lists fit a narrow settings panel; the panel scrolls
  sideways when it has to.
- Map: Ctrl+F, Ctrl+G and the group keys 0–9 work anywhere on the map; ◀ ▶ appear when not all
  group chips fit.
- Saving over a project file that was changed since it was opened, e.g. in a second window,
  asks first. Saving into a folder without permission, or over a read-only project file, gives a
  plain message, and the file paths of the steps stay as they were.
- Filter pane: **All**, then **Apply**, on many values no longer freezes, and the project no
  longer stores every value: a big selection is stored as the values left out. The value lists
  sort text in the order of *Sort*.
- The Parameters dialog works out formulas in the background: a slow formula doesn't block it.
- A connection test's error shows below the button, in full, and can be copied. A test's result
  stays with its connection when another one is selected meanwhile.
- A table can't get an empty name.
- Higher contrast for hints, placeholders, the map's step rows and colored texts (e.g. in Run
  results); the first window fits the screen.
- Run results show how long the run took. Before, they added up the time of the steps that
  worked, so a run whose slow step failed took "0.00 s". A table that is turned off is no error
  in the status bar.
- A step whose result was kept from before shows its messages again, e.g. the warnings of an
  import. Before, they showed only when it was calculated.
- "1 row" and "1 column" in the data panel, the tables list and Run results.
- Help → Plugins and the status bar warn about folders in `TAFL_PLUGINS` that don't exist.

### Command line

- Ctrl+C stops a run, also during a formula, at once: "Error: Stopped", exit code 130. Each
  table is printed as soon as it is calculated, and after Ctrl+C also the steps of the stopped
  table, so the output shows what ran. Each line reaches a log file at once, also when the run is
  ended; a step's summary is cut after 300 characters, as in the window. A Ctrl+C that comes
  while the run ends no longer makes `tafl.exe` hang.
- `show` says why a table is skipped, and exits with 0 for a table that is turned off.
- Plain messages for a project file that isn't there, a folder, or a file that can't be read.
- A parameter formula that fails because of a `--set` value of another type says so.
- `--rows` must be at least 1, and a table of one row says "1 row". Every argument has a help
  text, and `--help` lists the exit codes.
- Warnings for plugin folders given with `--plugins` or in `TAFL_PLUGINS` that don't exist.
- Without Unicode, tables with symbols in their data line up.

### Parameters

- The message for a name that can't be used gives the rule: letters A–Z, digits, _ and spaces,
  starting with a letter or _. On the command line, such a name that nothing uses only gets a
  warning.

### Results that change

Where an import now gives numbers or dates that later steps of an old project took for text,
change those steps, or switch off **Detect numbers and dates** in the import (then every column
is text).

- CSV with **Detect numbers and dates**: values with only thousands separators (1.000, 2.500)
  are 1000 and 2500, not 1 and 2.5. Amounts (1.234,50 €, 123,45-) and percentages (12,5% is
  0.125) are numbers, not text, so e.g. `REPLACE([Price], ' €', '')` or a filter for `5%` stops
  with an error. A column whose values show a decimal point is read with one also in a file with
  decimal commas: times like 08.30 become 8.3 (choose the decimal separator *Comma* to keep them
  text).
- CSV: a file without a delimiter in its first line is one column (values like 1.234,50 were
  split at the comma). With *Detect automatically*, a UTF-8 file with a few wrong bytes is read
  as UTF-8, not as Windows (ANSI). Line ends converted twice (`\r\r\n`) no longer leave an
  invisible character (`\r`) at the end of the last column's values.
- **Detect numbers and dates** (CSV and database imports): whole numbers of up to 19 digits are
  exact whole numbers, longer ones stay text with a warning; both were decimal numbers, so a
  formula like `[Id] + 1` on longer ones stops now. Date-times with two-digit years
  (31.12.25 08:30) are date-times, not text.
- Two-digit years 30 to 69 are 1930 to 1969: the detection of the imports and formats such as
  dd.mm.yy made them 2030 to 2069. *Change type* without a format, and typed values in *Filter
  rows*, *Replace* and *Fill*, read 31.12.25 as 2025, not as the year 25.
- Excel: cells with only a time are times, not date-times on 31.12.1899, so formulas such as
  `STRFTIME` and filters on them need a change.
- Parquet: decimals without decimal places are whole numbers when every value fits; smaller
  number types (e.g. Int32, Float32) become the usual whole and decimal numbers, so formulas on
  them calculate with more digits; categories become text.
- SQL Server imports: `numeric` and `decimal` columns keep their digits (see Databases), as
  whole numbers or exact decimals instead of decimal numbers.
- *Sort* and *Number rows* order text differently (see above).
- *Change type* → Whole number keeps all digits. Numbers → text writes the text and `%` of
  number formats, `General` and `@` write the number as it is (1,5, not 2), a comma after the
  digits divides by 1000 (`0.000,` writes 1234,5 as 1,235), and formats it can't write stop the
  step.
- *Change type* to a date or date-time without a format reads each text in its own format, so a
  column with 2025-12-31 and 31.12.2025, or with dates next to date-times, gets no empty values
  (a date alone is that day at 00:00). Before, only the format of most values was read.
- *Aggregate*: *Sum* of a date or date-time column, and *Average* or *Median* of a text column,
  stop the step with a message (they gave empty values).
- `UPPER` writes ß as SS.
- *Merge* keeps the type of this table's key columns, except in a full join whose other table's
  keys don't fit it.
- CSV exports write decimal numbers with at most 15 significant digits (1,11, not
  1,1099999999999999), infinite and not-a-number values as empty (they were inf and NaN), and
  times as hh:mm:ss (they were 08:30:00.000000000).
- SQL Server: a connection without a driver of its own no longer falls back to Windows' driver
  "SQL Server" (enter it in the connection to keep it). Exports write date-times with a time
  zone in that zone's local time, not in UTC.
- SQL Server exports by key store and find values as *Add the rows* does, and *Update* and
  *Upsert* refuse keys that are equal as their column holds them; `datetimeoffset` columns get
  the zone's offset, or this PC's, in every mode, and `char` and `varchar` columns the
  characters of their collation, also with *Add* (see Databases).
- SQLite: exports write whole seconds without `.000000`, also when other values have fractions
  (a key no longer finds a row written before as 08:00:00.000000); *Run SQL command* refuses
  `BEGIN`, `COMMIT` and `ROLLBACK`.
- *Rename files* leaves files that already have their new name; *Move* and *Copy files* with
  *Replace it* stop when two listed files would get the same name.

### Other

- A plugin that calls `sys.exit()` (or raises SystemExit or KeyboardInterrupt) no longer ends
  the app or the command line: it is a load error, or an error of its step (also from its
  `migrate`, `summary` or `fingerprint` function).
- An import that can't tell whether its data changed is read again for every calculation, also
  on Python 3.12, whose clock could make two quick calculations share an old result.
- Big tables: the results kept for the previews take at most a quarter of the installed memory
  (it was a fixed 4 GB), and only the last two settings of each step are kept, so memory no
  longer grows with every edit.
- The download's `README.txt` explains how to open a project, what removing the folder leaves,
  and a batch file for scheduled runs with a log.

### For plugins

- `SkipRest(message, df=None)` in `tafl.api`: ends the table at this step without an error.
- `source_params` has the new setting `no_files` (its default keeps the old behaviour);
  `source_files` can then give no files, and `combine([])` gives a table with only the File and
  Path columns. For a folder, `source_files` notes the files and the folder in
  `ctx.imported_files` and `ctx.imported_folder`, which the later steps of the table get.
- `@action(..., checks=)`: a function `(params, vc)` that gives the problems the parameters
  can't see on their own, e.g. with `ValidationContext.imported` (whether the table's import read
  files from a folder). They stop the step before it runs; for exports and commands they show as
  warnings while the project is edited.
- `TableResult.stopped_messages`: the messages of the step that was running when the run was
  stopped.
- `files.replace_file(target, warn)` writes a file safely; `copy_file`, `move_file` and
  `delete_file` change a file completely or not at all (a step that changes many files does it
  in `with files.batch():`); `name_problem` and `check_folder` check names and folders first;
  `files.read_error` gives a plain message for a file that can't be read.
- `dtypes.parse_integers`, `parse_decimal`, `float_loses_digits`, `text_sort_key` (for an
  expression or a Series) and `text_key`; `normalize(..., exact=True)`;
  `infer_types(..., warn=)`.
- Connectors: `input_sizes(df, types, temporary)`, `stage_types`, `fit_frame` and
  `read_table_sql`, `Database.execute_many(..., sizes=)`; `column_types` may give lengths and
  digits (`nvarchar(50)`, `decimal(10,2)`, `datetime2(0)`; SQL Server: a UTF-8 `varchar` with
  its collation); `make_series` keeps the digits of
  decimals (Int64, Float64 or Decimal), and stops with the message of an `ActionError` value,
  with `{column}` standing for the column's name.
- `xlsx.replace_sheet` returns the name of the sheet it replaced, as the workbook has it, or
  None when it added the sheet (it returned True or False).
- A summary gets `?` for a required setting that is still empty.

## 0.2.0 – 2026-10-16

The first version with a Windows download: a folder with `tafl-app.exe` (the window) and
`tafl.exe` (the command line), no Python needed. Unzip it, start `tafl-app.exe`, and open
`examples\demo.tafl` to try it. New: parameters, values that the whole project uses, and help
with formulas (a list of the functions, a formula window, checks while typing).

### For plugins

- The Python package is called `tafl` now, like the app: plugins import from `tafl.api` instead
  of `etl_tool.api`, and the base class of `ActionError` and `Cancelled` is `TaflError` (it was
  `EtlError`). A plugin that still imports `etl_tool.api` doesn't load, and its error says what
  to change.
- New in `tafl.api`: `parameters` (the project parameters and how `{Name}` is filled in),
  `all_results` and `split_name`; `Connector.literal`, `sql_spans`, `fill_sql`, `missing_table`
  and `column_types`, which a connector can override for its database; `expressions.tokenize`,
  `column_names`, `is_panic` and `evaluate(..., condition=True)`; `P.Expression(creates=...)`
  for the formula of a new column; `accepts` of every setting (a value of the wrong kind);
  `dtypes.type_label`; a `warn` function for `xlsx.replace_sheet`.

### Updating an installation from source

```
git pull
.venv\Scripts\python -m pip install -r requirements.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\python tools\create_shortcut.py
```

The first `pip install` brings the libraries to the tested versions (tzdata is new). The second
one writes the commands `tafl` and `tafl-app` again: until then they look for the package by
its earlier name and don't start. The last line renews the desktop shortcut, whose icon file
moved. If a folder `src\etl_tool` is left (with only Python's cache files in it), delete it.

### Parameters

- **Project → Parameters** (also in the toolbar): values the whole project uses, written as
  `{Name}` in the settings you type, of steps and of connections: file names, folders, texts,
  column names, formulas and SQL. A value is fixed (`2026-10-01`, `500`, `D:\Reports`) or a
  formula (`=TODAY() - 1`) that can use the parameters above it. The dialog shows each value as
  it is now, or what is wrong.
- Formulas are worked out when the project opens, when the parameters change, on **Reload
  data** and for every run; the previews in between keep the values. A formula may take at most
  5 seconds.
- In formulas a parameter is a value of its type (`[Date] = {Day}` compares dates, a negative
  number is `(-5)`), and its text inside quotes and column names (`[Sales {Month}]`). In SQL it
  is written for the database (`CAST('2026-10-15' AS date)` on SQL Server, `N'…'` texts), its
  text inside '…'; names and comments stay as they are (found where SQLite and SQL Server find
  them, so a value can't end or start one). In file names and texts a fixed value stays as it
  was written (`2.50`).
- In formulas and SQL a value never joins a word or a number next to it: `Sales_{Year}` becomes
  `Sales_ 2026`, not the table `Sales_2026`. In SQL `5-{Offset}` with -5 becomes `5- -5`.
- SQL Server: the arguments of `EXEC` get constants, as SQL Server needs there (also in
  `EXEC (…) AT` a linked server): a date as `'20261015'`, a date-time as
  `'2026-10-15T08:30:00.000'`, read the same in every language setting.
- A fixed date-time with a time zone (`2026-10-01 08:30+02:00`) is that moment in local time in
  formulas and SQL, as `NOW()` is.
- Inside '…' a value is only text, but a text that is itself run as SQL (`EXEC('…')`,
  `sp_executesql N'…'`) makes it code there: give such a value to the dynamic SQL as a
  parameter instead (the README shows how).
- A `{Name}` that is no parameter is an error in a formula (outside quotes and column names)
  and, in a project with parameters, a warning in other settings.
- Formula fields: `{` lists the parameters with their values (also inside column names),
  `{Name}` has its own color (red where it would be an error), and the line under the
  formula and the formula window use the values.
- `tafl run --set Name=VALUE` (and `tafl show`) gives a parameter another value for one run;
  the run lists the values it used.
- Renaming a parameter renames it in the steps, in the other parameters and in the
  connections.

### Formulas

- **Formula functions** (F1): every function with what it does, how it is written and an
  example, with a search; names from SQL Server and spreadsheets find what to use instead.
- **Formula window** (F2): a big editor with the columns, the functions and a preview of the
  result on the first 1,000 rows.
- **A line under each formula** shows what it gives, or what is wrong, while you type; the
  mistake is underlined and a misspelled name can be corrected with one click.
- **Suggestions while typing**: columns after `[`, functions and keywords after two letters.
- **Colors** for columns, functions, keywords, texts, numbers and comments; an unknown
  `[column]` is red, and the matching bracket is marked.
- Clearer messages: comments in formulas, a formula that ends too early, functions that don't
  exist (with what to write instead), columns that differ only in upper and lower case.

### Safer with project files from others

Opening a project calculates it. Formulas can only use the data of their step (no files,
network or settings), and imports roll back what their SQL query changed. See "Project files
from other people" in the README.

### Databases

- SQL Server: an error in a later statement of a SQL command fails the step, and nothing of the
  command is kept.
- Decimals that would be cut off in a whole-number column (1.5 → 1) are refused.
- Readable messages for values that don't fit their column, and for tables that can't be read
  (e.g. no permission).
- A query that fills a `#temp` table without `SET NOCOUNT ON` imports its result.
- SQL Server: a GO line inside a text or a comment of a SQL command no longer splits it into
  batches.
- SQL Server: when the ODBC driver can't read the SQL, the message says that it takes `{…}` for
  an ODBC escape (before, only "syntax error" in the language of Windows).
- Changing a connection's settings reads the data of its imports again (before, only
  **Reload data** did).

### Excel, "Replace only this sheet"

- A sheet with its own pivot tables, slicers or timelines is not replaced (move them to another
  sheet first); the step warns about other things the old sheet had of its own.
- On a sheet with only its header row, ranges down to row 2 follow the data.

### Other

- On Windows, a file or folder name with a `:` (e.g. a time, `08:30`) is an error; before, an
  export wrote the data into a hidden part of a file. So is a drive without a `\` after it
  (`C:data.csv`, a file in the current folder of drive C).
- A damaged project file shows a message that says what is wrong. Before, it gave an unexpected
  error, or closed the app when the app was started with it.
- A step setting of the wrong kind in a project file (e.g. a number where a table belongs) is an
  error of that step, with a message. Before, it gave unexpected errors.
- Project files that an editor saved with a byte order mark (BOM) open.
- Date-times with a time zone show in the grid and the filter pane on Windows: the time zones
  come from the tzdata package now.
- Tafl runs on Python 3.12 to 3.14. 3.15 doesn't work yet: DuckDB and pyodbc have no builds for
  it.
- The libraries' versions are pinned in `requirements.lock`; a weekly test runs the newest ones.
- The support for files and settings of an earlier name of the app was removed.

## 0.1.0 – 2026-10-15

The first public version.
