# Tafl user guide

Tafl is a desktop app for preparing data. You build a table step by step, from an import through
filters, calculations and merges to an export, and see the data after every step. A project is
saved as a `.tafl` file, and you run it by hand or every morning with the Windows Task Scheduler.

This guide is for people who prepare data for reports, exports and databases, and who know Excel
and some SQL, but not Tafl. It starts with a first project, then explains the window, every
action, formulas, the project map, parameters, databases, files, data sheets and scheduled runs. The
[README](../README.md) has more technical details, and [CHANGELOG.md](../CHANGELOG.md) lists what
changed in each version.

## Contents

- [1. Getting started](#1-getting-started)
- [2. Your first project step by step](#2-your-first-project-step-by-step)
- [3. The window](#3-the-window)
- [4. Actions](#4-actions)
- [5. Formulas](#5-formulas)
- [6. The project map and groups](#6-the-project-map-and-groups)
- [7. Parameters](#7-parameters)
- [8. Databases](#8-databases)
- [9. Excel and files](#9-excel-and-files)
- [10. Data sheets](#10-data-sheets)
- [11. Days without data and a daily inbox](#11-days-without-data-and-a-daily-inbox)
- [12. Running projects on a schedule](#12-running-projects-on-a-schedule)
- [13. Plugins](#13-plugins)
- [14. Troubleshooting](#14-troubleshooting)
- [15. Tafl's ranges and known limits](#15-tafls-ranges-and-known-limits)
- [Keyboard shortcuts](#keyboard-shortcuts)

## 1. Getting started

### Install the download

The download needs no Python and no installation. Tafl runs on Windows 10 and 11.

1. Get `Tafl-<version>-windows.zip` from the
    [latest release](https://github.com/xv8mna/tafl/releases/latest).
2. Unzip it into a folder of yours, for example `C:\Tools`. The zip file holds a folder `Tafl`,
    so you get `C:\Tools\Tafl`. Keep the files in this folder together: the programs need the
    files next to them.
3. Start `tafl-app.exe` in that folder. This is the window. `tafl.exe` next to it is the
    command line program, for scheduled runs ([chapter 12](#12-running-projects-on-a-schedule)).

The programs are not signed. The first time you start one, Windows may say "Windows protected
your PC". Click **More info**, then **Run anyway**. Some organizations don't allow programs from
the internet at all: then ask your IT department.

The folder `Tafl` also holds:

- `README.txt`: start, settings, scheduled runs and licenses in short.
- `Guide.html`: this guide, with all pictures, to read without an internet connection.
- `examples`: the demo project `demo.tafl` with its data in `examples\data`, and
  `excel-check.tafl`, the example for [replacing one sheet](#replace-only-one-sheet) of a workbook.
- `licenses`: the licenses of Tafl and of the libraries it includes.

Tip: for a shortcut on the desktop, right-click `tafl-app.exe` and choose **Send to → Desktop
(create shortcut)** (on Windows 11 under **Show more options**).

You only need more for SQL Server connections: Microsoft's "ODBC Driver 18 for SQL Server" (17
works too). Without SQL Server, you need nothing else.

### Install from source

If you work with Python, you can run Tafl from its source code instead (Python 3.12, 3.13 or
3.14, and Git):

```
git clone https://github.com/xv8mna/tafl.git
cd tafl
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\tafl-app
```

`tafl-app` opens the window, `tafl` is the command line program. The
[README](../README.md#install) has the details, also how to update.

### The first start

At the first start the window is empty. The **Tables** panel at the top left says "No tables
yet". There are two ways to begin:

- **+ New table** starts a new table, in a new, unsaved project: with an import, or with data you
  copied ([chapter 10](#10-data-sheets)).
- **File → Open** (Ctrl+O) opens a project file (`*.tafl`).

![Tafl at its first start: no tables yet, with the + New table button at the top left](guide/first-start.png)

The window keeps its size and the layout of its panels for the next start.

### Open the demo

The demo is a small project with three tables: a customer list from Excel, orders from a CSV
file, and the revenue per customer.

1. Start `tafl-app.exe`.
2. Choose **File → Open** (Ctrl+O) and open `examples\demo.tafl` in the Tafl folder (in a
    source install: in the folder `examples` of the source code).
3. The demo opens in protected view, as every project file that Tafl doesn't know: a bar at the
    top of the window says so, and the data panel shows no data yet. Click **Trust this project**
    in the bar. You do this once: from then on, Tafl knows this file.
    [Projects from other people](#projects-from-other-people) explains why.

You can also drag `demo.tafl` onto `tafl-app.exe` in Explorer (not onto the open window).
A double-click on a `.tafl` file doesn't open it: `.tafl` files are not linked to Tafl.

The first table, *Customers*, is selected, and the data panel shows its data. Now look around:

- Click a table in **Tables** (top left). Its steps show below it in **Steps**, and the data
  panel in the middle shows the data after its last step.
- Click a step. The data panel shows the data after that step, and the settings panel on the
  right (**Step settings**) shows what the step does.

![The demo project: tables on the left, the steps of Orders, the data after step 4 and its settings](guide/demo-opened.png)

For example, click *Orders*, then step 4, *Merge with another table*. The columns Name and City
have just been added from *Customers*. Click step 3: they are not there yet.

Nothing is written while you look. The last steps of *Orders*, the exports, say "on run": they
run only when you run the project. Press **F5** (**Run project** in the toolbar): Tafl
calculates all tables and writes `orders.xlsx`, `orders.csv` and `revenue.xlsx` into
`examples\output`. [Chapter 3](#3-the-window) explains the window in detail.

### Help in the app

- **Help → User guide** opens this guide: `Guide.html` in the download, or this page on GitHub
  in a source install.
- **Help → Formula functions** (F1) lists every function you can use in formulas, with an
  example ([chapter 5](#5-formulas)).
- Many buttons and settings show a short explanation when you rest the mouse on them. The
  bottom of the settings panel explains the selected step.
- **Help → About Tafl** shows the version of Tafl and of the libraries it uses (Python, Polars,
  DuckDB, PySide6 and Qt), and the path of the log file.

### Where Tafl keeps its settings

Tafl keeps three things outside its folder:

| What | Where |
|---|---|
| Window size, panel layout, recent projects, the [projects you trust](#projects-from-other-people) | the registry key `HKEY_CURRENT_USER\Software\Tafl` |
| The log of the window (details of unexpected errors) | `%LOCALAPPDATA%\Tafl\tafl.log` (**Help → Open log folder**) |
| Your own plugins, if any ([chapter 13](#13-plugins)) | `%APPDATA%\Tafl\plugins` |

**Update to a new version**: close Tafl, delete (or rename) the old folder `Tafl`, and unzip
the new version in its place. Settings, log and plugins stay, as they are not in that folder.
Keep your own projects and data outside the folder `Tafl`, so that an update never touches them.

**Remove Tafl**: delete the folder `Tafl`. If you like, also delete the folders
`%LOCALAPPDATA%\Tafl` and `%APPDATA%\Tafl` (if they exist), and the registry key with regedit.

## 2. Your first project step by step

This chapter builds a small project from the start. Do the steps in Tafl as you read: each
section ends with what you should see.

### What you will build

The result is an Excel file with the revenue per customer, made from two files:

- `orders.csv`: 200 orders, as German accounting software exports them: semicolons between the
  values, decimal commas (`82,03`), dates as `27.02.2026`, and German column names: Bestellnr
  (order number), Kundennr (customer number), Datum (date), Netto (net amount) and Status. The
  status is `offen` (open), `geliefert` (delivered) or `storniert` (cancelled).
- `customers.xlsx`: the 6 customers, an Excel list with a title in its first row. The columns
  are Kundennr, Name and Ort (city).

Tafl reads both as they are. The first steps give the columns English names.

Prepare a folder for the project:

1. Make a folder, for example `C:\Reports\first`, with a subfolder `data`.
2. Copy `orders.csv` and `customers.xlsx` from `examples\data` in the Tafl folder into
    `C:\Reports\first\data`.

### Start a project

1. Choose **File → New project** (Ctrl+N). If another project is open, Tafl asks first, and
    offers to save it if it has changes.
2. Choose **File → Save as** (Ctrl+Shift+S), go to `C:\Reports\first` and save the project as
    `first.tafl`.

The title bar now says "first.tafl — Tafl".

Why save first: a file inside the project's folder is stored with a path relative to the
project file, here `data/orders.csv`. You can then move or copy the whole folder, and the
project still finds its files. (A file you choose before the first save is stored with its full
path; saving into the folder later makes it relative too.)

### Import the orders

1. Click **+ New table** below the Tables panel and choose **Import CSV / text files**.

    ![The + New table menu with the data sheets and the imports, Import CSV / text files highlighted](guide/first-new-table-menu.png)

    A new table *Table 1* appears with one step, *Import CSV / text files*. Its dot is grey-blue
    and the settings say "Not complete yet: fill in File.": nothing is wrong, the step just needs
    its file.

2. In the settings panel, click **…** next to **File**. The file dialog opens in the project's
    folder. Choose `orders.csv` in the folder `data`.

The field shows `data/orders.csv`, and the table is renamed to *orders*, after its file. The
data panel shows the data: "200 rows × 5 columns".

![orders.csv imported: 200 rows, with the type of each column under its name](guide/first-import.png)

Under each column name is the type Tafl detected: Bestellnr *integer*, Kundennr *text*, Datum
*date*, Netto *number*, Status *text*. **Delimiter**, **Encoding** and **Decimal separator**
are set to **Detect automatically**: Tafl found the semicolons, the decimal commas and the
dates by itself, and the box at the top of the settings says so ("Encoding utf-8, delimiter
semicolon, decimal comma"). Kundennr stays text because of its leading zeros (`00017`): as a
number, they would be lost.

The grid shows dates in your Windows date format and decimals with your decimal separator. The
values themselves don't depend on it.

Tip: a text field applies what you typed when you press Enter or leave the field. Lists and
checkboxes apply at once.

### Rename the columns

1. Click **+ Add step** below the Steps panel and choose **Columns → Rename columns**.

    ![The + Add step menu with its categories, and the Columns submenu open](guide/add-step-menu.png)

    A new step goes after the selected step. Here that is the import, so the new step becomes
    step 2.

2. The step starts with one empty row: **Column** and **New name**. In **Column**, choose
    `Bestellnr` from the list (or type it). In **New name**, type `OrderNo` and press Enter.
3. Click **+ Add** for the next row, and fill in the others the same way:

    | Column | New name |
    |---|---|
    | Bestellnr | `OrderNo` |
    | Kundennr | `CustomerNo` |
    | Datum | `Date` |
    | Netto | `Net` |

![Rename columns: Bestellnr to OrderNo, Kundennr to CustomerNo, Datum to Date, Netto to Net](guide/first-rename-settings.png)

The step list shows step 2 as "Rename Bestellnr → OrderNo, Kundennr → CustomerNo, …", still with
200 × 5. The grid shows the new names.

Tip: while a row is empty, the step is *incomplete* (grey-blue, "incomplete" in the step list).
Fill the row in, or remove it with **✕** at its end.

### Filter the rows

Cancelled orders don't count as revenue.

1. Click **+ Add step** and choose **Rows → Filter rows**.
2. In the first condition, choose **Column** `Status`, the operator **does not equal**, and type
    `storniert` as **Value** (Enter).
3. Leave **Rows must match** at **all conditions (AND)** and **Then** at **Keep matching rows**.

![Filter rows: keep the rows where Status does not equal storniert](guide/filter-rows-settings.png)

156 rows are left. The step list shows the size after each step on the right, so you see at a
glance where rows disappear: 200 × 5 after step 2, 156 × 5 after step 3.

The other operators, and how to write numbers and dates in a condition, are in
[chapter 4](#rows-filter-sort-fill-and-check).

### Calculate a column

Add the gross amount, the net amount with 19 % VAT.

1. Click **+ Add step** and choose **Calculate → Calculate columns**.
2. Type `Gross` into **Column name**.
3. Click into the formula field below it and type `ROUND(`, then `[`: a list of the columns
    opens. Choose `Net` from it (or keep typing). Type the rest, so that the field says
    `ROUND([Net] * 1.19, 2)`, and press Enter. Column names are written in square brackets.

![Calculate columns: Gross = ROUND([Net] * 1.19, 2), with the first results under the formula](guide/first-calculate.png)

While you type, the line under the formula shows what it gives, for example "→ number: 97.62,
435.6, 1766.46, … · no errors in all 156 rows". If something is wrong, it says what instead.
The table now has 6 columns: Gross is the last one. [Chapter 5](#5-formulas) has all about
formulas.

### Add up per customer

1. Click **+ Add step** and choose **Calculate → Aggregate**.
2. Under **Group by (empty = one total row)**, tick `CustomerNo`.
3. Under **Calculate**, the first row is already there: leave **Sum**, choose the column
    `Gross`, and type `Revenue` as the result name.
4. Click **+ Add**. Choose **Count rows** in the new row (it needs no column) and type `Orders`
    as the result name.

![Aggregate by CustomerNo: the sum of Gross as Revenue and the number of orders, 7 rows](guide/first-aggregate.png)

The result has 7 rows × 3 columns: CustomerNo, Revenue and Orders, one row per customer. Six of
them are in the customer list; 09999 is not (it will matter in the next section). Without a
result name, Tafl names the column itself.

### Bring in the customer names

The names and cities are in `customers.xlsx`. They come in through a second table.

**The customer table:**

1. Click **+ New table** and choose **Import Excel files**.
2. Click **…** next to **File** and choose `customers.xlsx` in the folder `data`. The table is
    named *customers*.

The grid looks wrong at first: the column names are "Kundenliste (Stand 01.10.2026)",
"Column 2" and "Column 3", and the real column names are in the first row. The sheet has a
title in row 1 and an empty row 2; the column names are in row 3.

3. Set **Row with the column names** to `3`. Now the table has 6 rows × 3 columns: Kundennr,
    Name, Ort. **Sheet** stays empty: that means the first sheet.

![customers.xlsx imported with the column names in row 3](guide/excel-import.png)

4. Add **Columns → Rename columns**: Kundennr → `CustomerNo`, Ort → `City`.
5. Add **Text → Clean text**. Under **Columns (empty = all text columns)**, tick `Name`, and
    tick **Replace repeated spaces with one**.

Some names in the list have spaces at the start and end, or several spaces in a row inside.
**Remove spaces** (at start and end, the default) and **Replace repeated spaces with one** tidy
them up: they become "Müller GmbH" and "Bäckerei Weiß".

**The lookup:**

6. Click *orders* in the Tables panel. Its last step, *Aggregate*, is selected, so the next step
    goes after it.
7. Click **+ Add step** and choose **Combine → Merge with another table**.
8. Choose **Other table** `customers`.
9. Under **Match rows where**, choose `CustomerNo` in **Column in this table** and `CustomerNo`
    in **equals column in the other table**.
10. Leave **Merge type** at **Lookup (first match, row count stays)**.
11. Under **Columns to add (empty = all)**, tick `Name` and `City`.

![Merge with another table: the customer names and cities looked up by CustomerNo](guide/first-merge.png)

The table has 7 rows × 5 columns now, with Name and City. Customer 09999 is not in the list, so
its Name and City stay empty. The box at the top of the settings says so: "6 of 7 rows matched, 1
without a match: 09999". A lookup never changes the number of rows: it only adds columns.
The other merge types (joins, keep rows with or without a match) are in
[chapter 4](#combine-merge-and-append-tables).

### Sort the result

1. Click **+ Add step** and choose **Rows → Sort**.
2. Choose **Column** `Revenue` and **Order** **Descending (Z→A, 9→1)**.

The customer with the most revenue is now at the top. The step list shows "Sort by Revenue ↓".

### Export to Excel

1. Click **+ Add step** and choose **Export → Export to Excel file**.
2. Type `output/revenue.xlsx` into **File** (Enter). The folder `output` is created by the
    export when it doesn't exist.
3. Type `Revenue` into **Sheet name** (instead of `Sheet1`).
4. Under **Formats for single columns**, click **+ Add**, choose the column `Revenue` and type
    `#,##0.00 €` as **Excel format**.

![Export to Excel file: output/revenue.xlsx, sheet Revenue, Revenue formatted as #,##0.00 €](guide/first-export-settings.png)

The box at the top of the settings says "This step runs when you run the project (F5). Nothing
is written while you edit." The step list shows "on run" for it. An export never writes while
you build or look at a project: only a run does.

The other settings can stay as they are: a bold header row with filter buttons, column widths
that fit the content, dates as `dd.mm.yyyy`. [Chapter 9](#export-a-formatted-excel-file) explains
them.

### Name the table

The table is still called *orders*, after its file. Double-click it in the Tables panel (or
select it and press F2), type `Revenue by customer` and press Enter.

### Run and save

1. Press **F5** (**Run project** in the toolbar).

The **Run results** open at the bottom of the window. The first line says "Run finished at …: 2
tables, no errors" and how long the run took. Below it are the tables with their steps, each
with its rows × columns and its time. Click the arrow in front of the export step to see the
file it wrote: "Wrote 7 rows to C:\Reports\first\output\revenue.xlsx (sheet 'Revenue')".

![Run results after F5: every table and step, with the file the export wrote](guide/first-run-results.png)

2. Open `C:\Reports\first\output\revenue.xlsx` in Excel: one sheet *Revenue* with the 7
    customers, the revenue formatted in euros.
3. Close the workbook in Excel, then save the project in Tafl: **File → Save** (Ctrl+S).

The project is the recipe, not the result: the next run reads the files again and writes a new
`revenue.xlsx`. Try it: in *Revenue by customer*, click step 3, *Filter rows*, change **Then** to
**Remove matching rows** (now only the cancelled orders are left), and press F5. The export
replaces the file. Then change it back (or press Ctrl+Z) and run again.

Tip: close the file in Excel before you run. An export can't replace a file that is open in
Excel: the run reports that the file is open in another program, and the old file stays as it
was.

### What next

- See the project as a map of its tables: press Ctrl+2 ([chapter 6](#6-the-project-map-and-groups)).
- Run it every morning without opening Tafl ([chapter 12](#12-running-projects-on-a-schedule)).
- Look up the other actions in [chapter 4](#4-actions).
- Bring in data that is not in a file, such as a list in a mail ([chapter 10](#10-data-sheets)).

## 3. The window

### The parts of the window

![The parts of the window, numbered: tables, steps, data, filters, settings, toolbar](guide/window-parts.png)

1. **Tables**: the tables of the project.
2. **Steps**: the steps of the selected table.
3. The data panel: the data after the selected step. Its title line shows the table, the step
    ("after step 6: Calculate Gross, Month, Size"), the size ("156 rows × 10 columns") and how
    long the step took ("0.13 s"), or "cached" when the result was already there.
4. **Filters**: opens the filter pane beside the grid.
5. **Step settings**, the settings panel: the settings of the selected step, with its help text
    at the bottom.
6. The toolbar: **New project**, **Open**, **Save**, **Tables** and **Map** (the two views),
    **Find** ([the Find panel](#the-find-panel)), **Undo**, **Redo**, **Run project**, **Stop**,
    **Reload data**, **Connections** and **Parameters**.

The menus are **File**, **Edit**, **Project**, **View** and **Help**. **File → Exit** closes the
window. The status bar at the bottom shows short messages, such as "Opened demo.tafl" or "Run
finished — see Run results". Drag the borders between the panels to change their sizes. Tafl keeps
the layout.

A project that Tafl doesn't know opens with a bar at the top of the window:
[Projects from other people](#projects-from-other-people) explains it.

### The Tables panel

Click a table to see the data after its last step.

- **+ New table** starts a table. Its menu lists the imports, and **Start from another table**
  to continue from the result of another table. **Paste from clipboard** and **Empty sheet** open
  a data sheet, for data that is not in a file ([chapter 10](#10-data-sheets)).
- **+ Group** makes a group. In the Tables panel, groups are folders: drag tables into them.
  Groups are most useful on the map ([chapter 6](#6-the-project-map-and-groups)).
- Double-click a table (or press F2) to rename it. Drag a table to move it. A name that another
  table has, also in another case (`orders` beside `Orders`), or the id of another table (`t2`) is
  refused, and so is a name of more than 1,000 characters.
- Del deletes the selected table. Tafl asks first, and names the tables that use it.
  **Edit → Undo** brings it back.

Right-click a table for **New table**, **New group…**, **Rename**, **Duplicate**, **Run this
table**, **Turn table off**, **Move to group** and **Delete**.

- **Duplicate** makes a copy of the table, named for example *Orders (copy)*, in the same group,
  with all its steps, notes and filters. Its exports and commands are copied too: they write to
  the same files as those of the original until you change them.
- **Move to group** lists the groups and **New group…**, and for a table in a group **Remove from
  group**.

Right-click a group for **Rename**, **Color**, **Turn all its tables off** (or on) and **Ungroup
(the tables stay)**.

A table that is turned off is shown in grey italics. It is not calculated, and its exports
don't run. A table that uses it, directly or through other tables, can't be calculated either: it
shows as *skipped*, "it uses “Orders”, which is turned off" (or "…, which is skipped" for a table
that uses a skipped one). That is no error, also when tables use each other in a circle. Turning a
table off is handy while you work on a big project, or to keep a table you don't need right now.

Tables are calculated when you look at them: when a project opens, its first table and the
tables it uses; then each table you click. A table that wasn't calculated yet has a blue dot
and the tooltip "Not calculated yet". On the map, all tables are calculated. In
[protected view](#projects-from-other-people), nothing is calculated until you trust the project.

### The Steps panel

Click a step to see the data after it. Each step shows its number, its action, a summary of
its settings, and on the right the size of the data after it ("156 × 10") or a word such as
"on run".

- **+ Add step** adds a step after the selected step.
- Drag a step, or press Ctrl+↑ or Ctrl+↓, to move it.
- Del deletes the selected step, without asking. Ctrl+Z brings it back.

Right-click a step for **Add step after this**, **Turn off**, **Duplicate**, **Move up**, **Move
down** and **Delete**.

![The right-click menu of a step: add a step after it, turn it off, duplicate, move or delete it](guide/step-menu.png)

A step that is turned off is dimmed and says "off": the data passes it unchanged. Turn a step
off to see what the table looks like without it, instead of deleting it. **Step is on** at the
top of the step's settings does the same. A step or a table that a project file stores as neither
on nor off ("Step is on: "maybe" is not true or false", see [Common messages](#common-messages))
offers both entries in its menus: **Turn on** and **Turn off** in the steps panel, **Turn table
on** and **Turn table off** in the tables panel and on the map, **Turn step on** and **Turn step
off** for a step on the map.

**Note (shown in the step list)**, under the settings, is a comment of yours. The step list
shows it after the summary, for example "Keep rows where Status does not equal storniert —
cancelled orders don't count".

### Status colors

The stripe at the left of a step and the dot in front of a table show its status:

| Color | Step | Table |
|---|---|---|
| Green | ok, with the size of its data | all steps ok |
| Red | error: the step says what is wrong | a step has an error, or it uses a table with an error |
| Orange | ok, with a warning (shown in its settings) | |
| Grey-blue | *incomplete*: a setting is missing | *incomplete* or *waiting* |
| Grey | off, or an export or command that runs only in a run ("on run") | turned off, or *skipped* |
| Dim brown | not calculated, because a step above it has an error or is incomplete | |
| Blue | not calculated yet | not calculated yet |

![Status colors of tables and steps: ok, off, incomplete, waiting, and not calculated (dim brown) after the incomplete step](guide/status-colours.png)

**Incomplete** is no error. A new step is incomplete until its required settings are filled
in. Its summary shows a `?` for what is missing ("Lookup ? on ?"). The grid shows the data
*going into* the step, so you can see the columns you choose from, and the settings say what to
fill in: "Not complete yet: fill in Other table, …". The steps after it are calculated once it
is complete.

![A step that is not filled in yet: the data going into it, and what is missing](guide/incomplete-step.png)

**Waiting**: a table that uses a table with an incomplete step waits for it. Its first step
says "waiting", and the grid says which table and step it waits for, for example "Step 1 waits
for “Orders”, whose step 9 is not complete yet".

**Error**: click the red step to see the message. The steps after it are not calculated, and the
tables that use this table get an error too ([Where errors show](#where-errors-show)).

A run is stricter than the window: it counts an incomplete step as an error, as it can't write
a correct result.

### The settings panel

The settings panel shows the selected step's action, its category, and for imports and exports
a short note ("first step of a table", "runs when the project is run").

- Text fields apply when you press Enter or leave the field. Lists, choices and checkboxes apply
  at once.
- SQL fields apply with Ctrl+Enter or when you leave them, as Enter starts a new line there.
- Formula fields apply with Enter; Shift+Enter starts a new line.
- A `*` after a name marks a setting the step needs.
- **…** next to a file or folder opens a file dialog. You can also type the path.
- Lists of settings (renames, conditions, formulas) have **+ Add** for a new row, and **▲**,
  **▼** and **✕** at the end of each row to move or remove it. A list of more than 1,000 rows
  shows only its number: the rows stay as they are.

The box at the top of the settings shows what the step reported when it was calculated: what an
import detected ("Encoding utf-8, delimiter semicolon, decimal comma"), how many rows a merge
matched ([chapter 4](#combine-merge-and-append-tables)), or for an export or a command that it
runs only when you run the project. Warnings and errors have boxes of their own, orange and red. A
box grows with its text up to 8 lines; a longer text scrolls, and you can select and copy it.

After a change, the table is calculated again in the background: "Calculating…" shows in the
title line of the data. You can go on working meanwhile.

**Run project** (F5) and **Save** (Ctrl+S) apply what you have typed in a field first, so
nothing typed gets lost.

### The data panel

The grid of the data panel shows the data after the selected step. Under each column name is its
type: *text*, *integer*, *number*, *date*, *date-time*, *time* or *true/false*. **Change type /
format** ([chapter 4](#columns-names-order-types-pivot-and-unpivot)) calls them *Text*, *Whole
number* (integer), *Decimal number* (number), *Date*, *Date and time* (date-time) and *True /
false*. More types come only from imports: *duration*, a length of time, for example an Excel
cell with the format `[h]:mm:ss`, *empty*, a database column without a value in any row, and
*list* and *record*, columns of lists and records from Parquet files or plugins (a plugin's own
values show as *object*).
Dates appear in your Windows date format and decimals with your decimal separator, with up to 10
decimal places. A smaller number that needs more, such as 0.000000000001, shows with an exponent
and at most 15 digits, as in Excel: `1E-12`. Time spans show as **Change type / format** writes
them, such as `2d 3h 4m` or `-20ms`, and binary values (from a database or a Parquet file) as hex
digits, such as `0x00FF`: a cell shows the first 249 bytes, Ctrl+C copies all of them. An empty
cell stays empty (its tooltip says "(empty)").

- Select cells and press Ctrl+C to copy them, for pasting into Excel (at most 2,000,000 cells;
  for more, export the table). Ctrl+A selects all cells.
- Right-click a cell for **Show only rows where City is “Hamburg”** and **Filter by City** (with
  the cell's column and value), or a column header for **Filter by …**. Both open the filter
  pane. A cell of a list or a record offers only **Filter by …**.

### The filter pane

The filter pane shows only some of the rows, without adding a step. It changes only what you
see: never the data of a step, a run or an export. It stays while you click through the steps,
so you can follow a few rows through a table.

1. Click **Filters** above the grid. The pane opens at its left.
2. Click **+ Filter** and choose a column (or right-click a cell or a column header).
3. The card of the column lists its values, with how many rows have each (with many rows, the
    card shows "…" for a moment first). Click a value, or select several with Ctrl+click and
    Shift+click.
4. Click **Apply** (or press Enter). A double-click on a value filters by that value alone.

![The filter pane: only the rows of Hamburg and Köln in March and April, without changing the table](guide/filter-pane.png)

The title line of the data then says, for example, "14 of 156 rows × 11 columns · filtered" (in
blue), and the button says **Filters (2)**.

- **Revert** goes back to the values that are applied. **Clear** stops filtering by the column.
  **✕** removes the card.
- **Search values…** shows only the values that contain the text you type, without regard to
  upper and lower case. The values that a search hides keep their choice: an applied value stays
  applied, and **Apply** changes only what you changed.
- **All** · **Possible** · **Excluded** · **None** select values quickly, of the ones shown if you
  searched. **Possible** are the values that the other filters leave; **Excluded** inverts a
  selection.
- Click **Value** or **Count** above the list to sort by it, and again for the other way round.
  Values that are applied stay at the top.
- Colors: the selected values are blue, the possible ones white, the others grey. The counts are
  the rows that pass the *other* filters.
- The button next to the column name switches the mode: **Values**, **Time periods** (dates by
  Year, Year-Quarter, Year-Month, Year-Week (ISO) or Date; a year before 1000 has four digits,
  `0050 Q2`), **Number ranges** (thresholds such as `500; 1000`), **Text length** and **Pattern
  (regex)**.
- With **Number ranges**, type the thresholds as in a step's settings: `1.000` is a thousand,
  `1,5` one and a half. The list next to the thresholds says where a value equal to a threshold
  goes. With `< x | ≥ x` (the default), 500 is in the range that starts at 500; with `≤ x | > x`,
  in the range that ends at 500.
- A column can have more than one filter, for example a date by month and by value: **+ Filter**
  offers the column again as "Date (another filter)".
- Several values of one card: rows with any of them. Several cards: rows that pass all of them.
- At a step that doesn't have the column, the card says "Not used at this step".
- **⋯ → Add as step (Filter rows by formula)** turns a card into a real step after the selected
  step, and removes the card. As a step, the filter applies in runs and exports too, and keeps the
  same rows: a time period of a date-time with a time zone by the local time of that zone, a
  pattern's `\w`, `\d` and `\s` as the letters, digits and spaces of all languages. A pattern that
  is more than plain text goes into a group in the step, `(^abc)`, so that a `^` or `$` in an odd
  place keeps the same rows. Where a step can't keep the same rows, the card says why and stays: a
  pattern with `\b`, time spans and date-times with a time zone that differ by less than a
  microsecond, or a picked text, a pattern or a column name with `{Name}` of a parameter, which a
  step would fill in. Where the step could keep other rows than the card, such as for a pattern or
  a time period, Tafl first runs it on the data at the selected step: where it would keep other
  rows, the card says so and stays.

Each table has its own filters. They are saved with the project, but they are no edits: undo
doesn't change them. A table shows 100 filters at most. More filters from a project file apply
and stay in the file: a line under the cards counts them.

### The Find panel

The Find panel finds steps anywhere in the project, and lists everything the project reads and
writes outside of it. It stays open beside the tables view and the map.

Click **Find** in the toolbar, choose **Edit → Find in project…** or press Ctrl+Shift+F: the panel
opens at the left, with the cursor in its search field. **View → Find panel** shows or hides it.
Drag its title to put it at the right or at the bottom; Tafl keeps where it is.

**Imports, exports and commands.** With an empty search field, the panel lists every step that
reads, writes or changes something outside the project, in the groups **Imports**, **Exports** and
**Commands** (file commands and SQL commands). Each result has two lines:

- its kind (**in**, **out** or **cmd**), the table, the step number and the action, for example
  "Daily orders · 5 · Export to Excel file";
- what it reads or writes: a file, folder or sheet ("daily orders.xlsx, sheet Orders in output"),
  or a connection and its database table or SQL ("revenue on Shop").

Paths are shown as the settings have them, relative to the project's folder; the tooltip has the
full path. A path with a parameter is shown as written and with the value now, as in the example
of [chapter 7](#7-parameters): "orders {Month}.xlsx, sheet {Month} in output now: orders
2026-03.xlsx, sheet 2026-03". The line above the results counts them: "2 imports · 2 exports · 2
commands". Before you run a project from someone else, this is the list to look at.

![The Find panel with an empty search: the imports, exports and commands of a project, with the files and the database each one reads or writes](guide/find-overview.png)

**Search.** Type into the field: the panel finds the steps whose texts contain all the words, in
any order, without regard to upper and lower case. It searches the names of the table, its group
and the action, the step's summary and note, and every setting you type: files, folders, sheets,
SQL, formulas, conditions and column names, also the connections (with their server and
database) and the parameters. A setting with a parameter is found by the parameter's name and by
its value now. What the list says about how a file is read or written is found too, for example
"to the Recycle Bin" or "first sheet". **Aa** makes upper and lower case count; **.\*** takes the
text as a regular expression, written as for the filter pane's **Pattern (regex)**: look-ahead,
look-behind and back-references don't exist there, and a brace is written `\{`, so a search for
the parameter {Month} as a pattern is `\{Month\}`. The panel says when a pattern is not valid.

The second line of a result shows the setting that matched, with the match marked, for example
"Match rows where, row 1 – Column in this table: CustomerNo", or "Group: Sources" when only the
name of the table's group matched. The line above the results says "4 steps in 2 tables", or
"Nothing found". A result of a step that has a problem or is turned off says so at the right:
*error*, *warning*, *incomplete*, *waiting* or *off*. Problems show once the step's table has been
calculated: on the map all tables are, in the table view the selected table and the tables it
uses (the **Problems** filter calculates the others).

**Go to a result.** Click it: Tafl selects its table and step, in the table view or on the map
(the box comes into view, and a collapsed group opens; that is a change of the map, as if you
had opened it, and Ctrl+Z closes it again). The panel stays open, so you can click through the
results. Enter or a double-click also puts the cursor into the setting that matched, and marks it
for a moment; for a step that is not complete yet, into the setting to fill in. F3 and Shift+F3
(**Edit → Find next** and **Find previous**) go to the next and the previous result from anywhere
in the window, also while you type in a setting or a note: what you typed is applied to its step
first (Ctrl+Z takes it back and shows that step again), and the keyboard stays in the step settings
instead of moving into a setting of the next step. When the current result leaves the list, for
example because you fixed its problem, F3 goes on with the result after its place (such as the next
error of the same table) and Shift+F3 with the one before, also after you change **Group by**.

![A search for CustomerNo: Enter went to the merge step of Orders, and the setting that matched is marked](guide/find-search.png)

**Filters**, the buttons below the field, show only some of the steps, with or without a search:

- **Problems**: steps with an error or a warning, steps that are not complete yet, and the steps
  waiting for them. Tafl first calculates the tables that were not calculated yet; meanwhile the
  line above the results says "calculating all tables…". If you select another table or change a
  step meanwhile, Tafl calculates that table first and then goes on with the others.
- **Off**: steps and tables that are turned off.
- **Changed**: steps changed since the project was opened, also new ones. A step whose settings
  are back as they were is not listed.
- **Uses {…}**: steps that use a parameter. The arrow next to it chooses one parameter, for
  example **{Month}**. When you rename that parameter, the filter follows the new name.

**Group by** sorts the results into groups:

- **Kind** (the default): Imports, Exports, Commands and Other steps.
- **Table**: the map group, the table, then its steps.
- **Place**: the folder or connection, the file or database table, then the steps that read or
  write it. This answers "which steps write into this file?". A folder written in two ways is one
  place, for example `output` and `C:\Reports\output` in a project saved in `C:\Reports`. A file
  command that takes the files the import read is listed under the import's folder and files,
  with the parameters' values now, as the import is, when the table's first step imports all
  files of a folder (CSV, Excel or Parquet); otherwise, e.g. after *Files in a folder*, it is
  under **Files the import read**. A database export or SQL command without a connection yet is
  under **No connection chosen**.

![Grouped by place: the folders and the connection Shop, with the files, the database table and the SQL of each](guide/find-place.png)

Keys: in the search field, Enter goes to the next result (Shift+Enter to the one before), ↓ moves
into the results, and Esc clears the field (in an empty field, Esc goes back to the view). In the
results, ↑ and ↓ go to the result before or after, as a click does, and Esc goes back to the
search field.

### Running a project

- **Run project** (F5) calculates all tables and executes their exports and commands.
- **Run this table** (Shift+F5, in the **Project** menu or a table's right-click menu) does the
  same for the selected table and the tables it uses. Their exports run too. During a run,
  both are off.
- **Stop** stops a running formula at once, and a database step within a moment, also a SQL
  Server query that gives no row yet, a long **Run SQL command** or an export that waits for a
  lock: the step's changes are rolled back. Another step that is running finishes first: an export
  to a file can take a while. The Run results then list what ran before the stop (exports
  included) and the steps that did not run.
- **Reload data** (Ctrl+R) reads all files and databases again and updates the status of every
  table.

A file that has changed is also read again by itself when its table is calculated again: when
you select the table again (after another table), change one of its steps, or run. Clicking a
step, or the table that is already selected, only shows what was calculated.

**Run results** open after every run (and with **View → Run results**). They list every table
and its steps, with the result, the time and the messages, such as the file an export wrote. A
step with a warning is orange and open, so that the warning shows, and the first line counts the
warnings ("…, no errors, 1 warning"). Double-click a line to go to that table and step, while
the project of that run is open. The arrow in front of a line opens and closes it.
[Run and save](#run-and-save) in chapter 2 has a picture.

If you close the window during a run, Tafl asks: **Wait, then close**, or **Stop the run**
(after the step that is running), or **Cancel**.

### Undo and redo

**Edit → Undo** (Ctrl+Z) and **Redo** (Ctrl+Y) work for every change to the project: steps,
settings, tables, groups, positions on the map, connections and parameters, up to 100 changes
back. The filters in the filter pane are not part of it.

Undo and Redo in the toolbar or the Edit menu first apply what you are typing in a setting or a
note, as saving and running do, so Undo takes back just that typing. Redo while you type has
nothing to redo: what you typed is a new change, and the status bar says so. Inside a text
field, Ctrl+Z and Ctrl+Y undo and redo the typing in the field.

A data sheet has an undo of its own, in its window. The undo of the project holds nothing of its
data ([chapter 10](#10-data-sheets)).

### Saving and opening projects

- **File → Save** (Ctrl+S) saves the project. A `•` in the title bar ("first.tafl •") means
  there are unsaved changes.
- Before another project replaces the open one, or the window closes, Tafl asks whether to save:
  **Save**, **Don't save** or **Cancel**. When the window closes, it first asks about each
  [data sheet](#an-unsaved-sheet-is-a-draft) that is still open with unsaved data.
- **File → Save as** (Ctrl+Shift+S) into another folder keeps every file path pointing at the
  same files. Files in the new folder (or below it) are stored relative to the project, others
  with their full path. So a copy saved elsewhere still reads and writes the same files as the
  original.
- **File → Open recent** lists the last projects.
- If the project file was changed since you opened it, for example in a second Tafl window,
  saving asks before it replaces those changes (**Save anyway** or **Cancel**; use **Save as**
  to keep both).
- A project from an older version of Tafl opens as usual. If some of its steps were saved by
  older versions of their actions, the status bar says so, for example "1 step(s) were updated to
  newer action versions; save to keep this".

A `.tafl` file is a text file (JSON): you can open it in a text editor to see what it does. If
you change it there, Tafl takes it for another file and opens it in protected view. A step
writes each table it uses as the table's id (`t1`, `t2`, …). In a file that you write yourself,
a step can name the table instead, in any case; a text like `t3` is always read as an id. So each
table needs a name of its own, also in another case: a file with two tables of one name doesn't
open, and the message names both.

### Projects from other people

A project can name any file, folder, server or database, and it works with your Windows rights.
So a project file that Tafl doesn't know opens in **protected view**: you read it first, and
nothing happens until you say so. A bar at the top of the window says "Protected view: this project
comes from somewhere else. Tafl has calculated nothing and touched none of its files or databases.
Read its steps first."

In protected view:

- You can read everything: all tables, steps and settings, the map, the connections and the
  parameters. The [Find panel](#the-find-panel) with an empty search field lists every file,
  folder and database the project reads or writes, and all its exports and commands.
- Nothing is calculated. The data panel says "Protected view: nothing is calculated until you trust
  this project." No file or folder is looked at, no database is opened, no query runs, and no
  formula of a parameter is worked out.
- **Reload data** is off. **Test connection**, **Edit in sheet** and the **Problems** filter of
  the Find panel say that they need trust.
- A run asks first: "Trust this project and run it?"
- You can change and save the project. It stays in protected view, and Tafl doesn't know the
  saved file either.

**Trust this project**, the button in the bar, says: this file may do what it says. Tafl doesn't
check the project for you. From then on it works like a project of your own:

- Tafl calculates a table as soon as you look at it: its first table when the project opens, with
  the tables that one uses, then each table you click, and all tables on the map.
- Its imports read the files and databases that the project names. A project can read whatever
  your Windows login can read, and a SQL Server connection signs in with your Windows account on
  the server that the project names.
- The SQL queries of database imports run at once, while you look. A SQLite file is opened for
  reading only, and Tafl rolls back what a query changes on SQL Server. But a SQL Server query
  that commits by itself keeps its changes: a rollback can't undo them.
- Formulas can only use the data of their step, but a formula can take a long time or a lot of
  memory.
- Exports and commands run only when you run the project.

So trust a project only when you trust the person it comes from and you have read it. Before you
run it, look at its exports and commands, above all **Delete files** and **Run SQL command**.

Tafl knows a project by the content of its file and by its folder (a SHA-256 value). The list of the
last 1,000 values is in the settings of this computer, not in the project: a project can't answer
for itself.

- A new project is trusted, and a file that you save from a trusted project is known.
- A copy of a known file in the same folder is known too. Only a copy of a state that you saved
  in this window asks again, after your next save of the original.
- A file in another folder opens in protected view once, also when you moved it yourself: its
  relative paths point to other files there.
- A file that was changed elsewhere, also by a colleague, opens in protected view again.
- A project that was in **File → Open recent** before Tafl had a protected view opens as before,
  once, whatever the file holds then.

`tafl.exe run` and `tafl.exe show` have no protected view: you start them on purpose, for one
project, and they calculate it at once ([chapter 12](#12-running-projects-on-a-schedule)). Read a
project in the window before you run it there.

## 4. Actions

Every step of a table is an action: an import, a change to the rows or columns, an export or a
command. This chapter is a reference of all actions, grouped as in the menus.
[Chapter 2](#2-your-first-project-step-by-step) shows many of them at work, with pictures of both
menus.

**+ New table** in the Tables panel lists the imports: every table starts with one (in a table
without steps, **+ Add step** lists them too). Above them, **Paste from clipboard** and **Empty
sheet** bring in data that is not in a file: the table then imports a file that the sheet wrote
([chapter 10](#10-data-sheets)). **+ Add step** lists all other actions in the
submenus **Rows**, **Columns**, **Text**, **Calculate**, **Combine**, **Export** and **Files**.
The new step goes after the selected step. Right-click a step for the same menu under **Add step
after this**.

What works the same in every action:

- Point at an action in a menu to see what it does. The same text is at the bottom of the
  settings panel.
- A setting whose name ends with `*` is required. Until it is filled in, the step is *incomplete*,
  and the settings say what is missing, for example "Not complete yet: fill in Columns." [The
  settings panel](#the-settings-panel) explains how settings are filled in.
- Where you choose several columns, tick them in the list and drag them into the order you want;
  **All** and **None** tick or untick all of them.
- Exports and commands (menus **Export** and **Files**) run only when you run the project (F5)
  or a table (Shift+F5). While you edit, the step list shows *on run* for them. The table passes
  through them unchanged.
- Values outside the ranges that Tafl takes in, such as a date after the year 9999 or a column
  name of more than 1,000 characters, stop the step with a message that says so
  ([chapter 15](#15-tafls-ranges-and-known-limits)).

### Imports: the first step of a table

**Files in a folder** makes a table of the files in a **Folder** `*`, one row per file.
**File names** is a pattern (`*` stands for any text, several patterns with `;`, e.g.
`*.csv;*.txt`); **Include subfolders (all levels)** looks into the subfolders too. The columns:
**File**, **Path** (below the folder, e.g. `2026\02\orders.csv`), **Folder** (the subfolder),
**Extension**, **Size** (in bytes), **Modified** and **Full path**. Use it to check what arrived in
a folder, or to choose the files for a file command: filter the table, then **Copy files** with
**Column with the files**: *Full path* copies exactly the files that are left.

**Import CSV / text files** reads a delimited text file, or all such files of a folder into one
table.

- **Read**: *One file* or *All files in a folder* (see [All files of a folder](#all-files-of-a-folder)
  and [chapter 11](#11-days-without-data-and-a-daily-inbox)).
- **Delimiter**: *Detect automatically*, *Semicolon ;*, *Comma ,*, *Tab* or *Pipe |*.
- **Encoding**: *Detect automatically*, *UTF-8*, *Windows (ANSI)*, *Latin-1 (ISO-8859-1)* or
  *UTF-16*.
- **Decimal separator**: *Detect automatically* (in a folder, for each file), or the one the files
  use.
- **First row has the column names** (on); off, the columns are *Column 1*, *Column 2*, …
- **Skip lines at the top**: for a title line above the column names.
- **Detect numbers and dates** (on): a column becomes an integer, number, date or date-time
  column when every value fits. Off: every column stays text.

Values with leading zeros, such as customer numbers (`00017`), postal codes and `00,5`, stay text
([Import the orders](#import-the-orders) shows an example). Amounts like `1.234,50 €` or `-$3.00`,
percentages like `12,5%` (0.125) and numbers like `,5` become numbers. Every value of a column
counts, not only the first rows. Numbers keep all their digits: whole numbers up to
9,223,372,036,854,775,807 are integers; longer ones, and a column with a number that a decimal
number would round (`12345678901234,5678`) or with an amount or a decimal whose whole part has more
than 15 digits (`1.234.567.890.123.456 €`), become exact decimals of up to 38 digits, as in
[Read a table or a query](#read-a-table-or-a-query). A column with a longer number stays text, with
a warning. Decimal numbers as programs write them (`0.30000000000000004`)
stay decimal numbers. The box at the top of the step's settings says what was detected, and so do
Run results under the step: "Encoding utf-8, delimiter semicolon, decimal comma".

Tip: if the columns look wrong, for example with a warning that rows have more values than the first
row, the first line is probably a title, not the column names. Set **Skip lines at the top** to
`1`. Empty lines at the top, and lines of only spaces or delimiters, such as the empty first row of
a sheet saved as CSV, are skipped by themselves.

A value with a quote in it must be in quotes, with its quotes doubled: `"24"" Monitor"`. A file
with `24";Monitor` stops the import with a message that names and shows the line, and so does a
value whose quote is never closed, or a quote out of place that would put parts of the next lines
into one value: correct the file, or have it exported again in that form. A value of several lines
is read as one when it is in quotes. Lines may end with CR LF, LF, or CR alone.

**Import Excel files** reads a sheet of an Excel workbook (xlsx, xlsm, xlsb, xls) or an
OpenDocument spreadsheet (ods), or the workbooks of a folder.

- **Read**: as for CSV. For a folder, add `;*.ods` to **File names** to read ods files too.
- **Sheets**: *One sheet* (**Sheet**: empty = the first sheet), *All sheets*, or *Sheets whose name
  matches* (**Sheet names**, e.g. `2025*` or `Jan;Feb`). With several sheets, a column **Sheet**
  names the sheet of each row. It is the first column (in a folder, after **File** and
  **Path**); **Add a column with the sheet name** turns it off.
- **Row with the column names** (`1`): the rows above it are skipped; `0` = no header row. `1` is
  the first row with content, also below empty rows; from `2` on, it is that row of the sheet.
- **Whole numbers as integers** and **Date-times at midnight as dates** (both on): Excel stores
  every number as a decimal number and every date as a date-time. These turn columns with only
  whole numbers into integer columns, and columns whose times are all 00:00 into date columns.
  Each sheet is converted on its own; a column with dates in one sheet and numbers in another
  becomes text.

Excel stores a type with each cell, and the import keeps it: nothing else is detected. Text
cells stay text, also when they look like numbers or dates (`123`, `00017`, `2025-01-31`), and
a column with both numbers and text cells becomes a text column (5 becomes `5`). **Change type**
turns such a column into numbers or dates. A cell with only spaces is an empty cell; in a CSV
file, a value of only spaces keeps its spaces in a text column (in a column of numbers or dates it
is empty). A column with a date after 9999-12-31, as a date format on a big number such as an ID
gives, becomes text, with a warning: "Due becomes text: its dates are outside the years 1 to 9999
that Tafl takes in, e.g. '10000-01-01'". A cell on Excel's day 60, which Excel shows as 29.02.1900,
a day that doesn't exist, stops the import: "Sheet 'Data' of days.xlsx, column 'When': the date
1900-02-29, first in row 3, doesn't exist (1900 was no leap year), although Excel counts it as its
day 60; a cell that shows only a time of day can be on that day too. Correct the cell in the
workbook". The row counts as **Row with the column names** does.

Example: `customers.xlsx` has a title in row 1 and the column names in row 3: see
[Bring in the customer names](#bring-in-the-customer-names).

Tips: a first column named like a title next to *Column 2*, *Column 3* means the column names
are further down. Empty rows are left out. Merged cells keep their value in the first cell only:
**Fill empty values** fills the others. Formulas give the results Excel saved; a workbook written
by another program may have none: open it in Excel and save it.

**Import Parquet files** reads a Parquet file, or all Parquet files of a folder. Parquet files
store the type of every column, so nothing has to be detected. (No export writes Parquet files;
only a [data sheet](#add-as-table) does.) Decimal numbers of 32 bits become the numbers they show:
0.1, not 0.10000000149011612. A date outside the years 1 to 9999, a time span of more than 10,000
years or an exact decimal of more than 38 digits stops the step; with **Values outside Tafl's
ranges** set to *Cut them to the limit, with a warning*, such dates and exact decimals are cut
instead ([Values outside the ranges](#values-outside-the-ranges)).

**Import from database** reads a table, a view or the result of a SQL query from a SQL Server or
SQLite connection: see [Read a table or a query](#read-a-table-or-a-query) in chapter 8. It has the
setting **Values outside Tafl's ranges** too.

**Start from another table** starts this table with the result of another **Table** `*`. Use it
to branch off: the demo's *Revenue by customer* starts from *Orders* and adds up its orders per
customer, while *Orders* is exported as it is. Changes to *Orders* flow through.

### Rows: filter, sort, fill and check

**Fill empty values** fills the empty cells of the chosen **Columns** `*`. **Fill with**: *the
value above (fill down)*, *the value below (fill up)* or *a fixed value* (**Value**). Example: an
Excel list that names each region only at its first store:

| Region | Store | Sales |
|---|---|---|
| North | Kiel | 100 |
| | Lübeck | 80 |
| South | Ulm | 120 |
| | Passau | 95 |

Fill down on Region writes North next to Lübeck and South next to Passau, so you can filter and
add up by region. A fixed value must fit the column: `none` in a number column stops the step
with "'none' is not a number (column 'Net')". A value that would round long whole numbers (with
more than 15 digits) stops the step too, and the message names a number that would change. So
does a value with decimal places in a whole-number column when a decimal number can't keep it:
`1234567890123456.78` would become `1234567890123456.8`. A column of exact decimals (from a
database or a Parquet file) keeps its type. A value with more digits before the decimal point gives
the column as many as it needs, and a value with more decimal places, such as `0,005` in a column of
2 decimal places, as many as it is written with: `1,50` gives a column of whole numbers 2 decimal
places. Zeros after the column's decimal places count as none: `7,00` fills a column of whole
numbers, and `1.0000` one of 2 decimal places, without a change of its type. An exact decimal holds
no NaN and no infinity: filling it with `NaN` or `inf` stops the step. A date-time
with more digits than the column holds, such as `2025-01-01 08:30:00.0005` in a column of
milliseconds (Parquet files can have them), makes the column finer, so that every value keeps its
digits; when a value of the column doesn't fit (nanoseconds reach only from 1677 to 2262), the step
stops with a message. A column without empty cells stays as it is. A column of lists or records can
only be filled down or up. A typed number is read as in **Filter rows**.

**Filter rows** keeps or removes the rows that match conditions.

- **Conditions**: rows of **Column**, **Operator** and **Value**. Operators: *equals*, *does not
  equal*, *is greater than* (*or equal to*), *is less than* (*or equal to*), *contains*, *does not
  contain*, *starts with*, *ends with*, *is one of (separate with ;)*, *is none of (separate with
  ;)*, *is empty*, *is not empty*. A step takes at most 4,000 conditions.
- **Rows must match**: *all conditions (AND)* or *any condition (OR)*.
- **Then**: *Keep matching rows* or *Remove matching rows*.
- **Upper/lower case matters** (off).

Values are compared with the column's type: `1.000,00` and `1000` are numbers in a number column;
`31.12.2025`, `2025-12-31` and `today` are dates in a date column. In a typed number with both
separators, the last one is the decimal one (`1.234,5` and `1,234.5`); a comma alone is a decimal
comma (`1,5`), and a point alone a decimal point (`1.5`), unless groups of three digits follow it:
`1.000` is one thousand. Currency signs and spaces are left out, and a minus can also be at the
end: `€1.000`, `-$3.00` and `1.000-` are numbers too. **Fill empty values** and **Replace** read
typed numbers the same way. With the 200 demo orders:
Status *does not equal* `storniert` keeps 156 rows, Net *is greater than* `1.000,00` keeps 116,
Date *is greater than or equal to* `01.09.2026` keeps 20. In a date-time column with a time zone
(a Parquet file can have one, for example UTC), a typed date-time, `today` and `now` are the local
time of that zone, as the grid shows it. `today` is the start of the day there; where a clock
change repeats midnight, as in Atlantic/Azores on the last Sunday of October, it is the first of
the two midnights. A date-time parameter alone, such as `{Now}` with `=NOW()`, is that moment of
this PC's clock, as in formulas. A typed date-time or time keeps all its digits: in a date-time
column of milliseconds, `2025-01-01 08:30:00.0005` equals no value and is between 08:30:00 and
08:30:00.001.

More about typed values, the same in **Fill empty values** and, unless a point says otherwise, in
**Replace**:

- A date-time with `Z` or an offset, such as `2025-12-31T08:30:00Z` or `2025-12-31 09:30+01:00`,
  is that moment in a column with a time zone. In a column without one, the step stops: "… has a
  time zone (Z), but column 'At' has none: use the date and time without it, as the grid shows
  them". A `T` between the date and the time works with or without seconds: `2025-12-31T08:30`.
- A date-time on a column of dates stops the step when it has a time of day: "'2025-01-01 08:30'
  has a time of day, but column 'Day' holds dates: use the date alone, or make the column
  date-times first (Change type / format)". Midnight is the date. A date-time parameter such as
  `{Now}` stops there too: use one with a date, such as `=TODAY()`. In **Replace**, a date-time with
  a time of day or with `Z` or an offset is no date on a column of dates: the column becomes text,
  with a warning.
- A number for a column of decimal numbers with more digits than a decimal number keeps, such as
  `12345678901234567`, stops the step, as it would find other rows: a decimal number keeps about
  15 digits. So does a number beyond the decimal numbers, such as `1e400`.
- In a column of binary values, a typed `0x` with hex digits, such as `0x00FF`, is those bytes;
  `0x` alone is no bytes. An odd number of hex digits stops the step. **Replace** compares binary
  values as the texts that it writes for them: their text, or, where some of them are no text, hex
  digits such as `0xFF00`. There a typed `0x` value is a text, and an odd number of hex digits
  doesn't stop the step.

*Contains*, *starts with* and *ends with* look at a text of each value that is the same on every
PC, as **Pivot** and **Split column** write it: `17`, not `17.0`; a date as `2025-12-31`, not as
the grid shows it with your Windows date format (`31.12.2025`); a date-time as
`2025-12-31 08:30:00`, in the local time of its zone; a time as `08:30:00.500`; a time span as
`1d 2h 3m`. So *contains* `31.12.` finds no date: use *contains* `-12-31`, or a date condition. In
a column of binary values, they look for the bytes of a typed `0x` value, and else, in a column of
binary values that are no text, at the hex digits that **Join texts** writes, such as `0xFF00`. A
column of lists or records (from a Parquet file) can only be *empty* or *not empty* here: for other
conditions, the message names a formula for **Filter rows by formula**, with a value of the type
of the items, such as `LIST_CONTAINS([Tags], 'a')` or `LIST_CONTAINS([Ids], 1)`.

Tip: empty cells never equal a value, but they count for *does not equal* and *does not
contain*. To find empty cells, use *is empty*.

Tip: in a text column, *is greater than* and *is less than* compare text, character by
character: `-14,2` is not greater than `-16`, `2026-05-01` is less than `31.03.2026`, and `8:15`
is not less than `08:30`. With a value that reads as a number, a date or a time, the step warns:
make the column numbers or dates first (**Change type / format**); for times, use **Filter rows
by formula**, such as `TRY_CAST([Start] AS TIME) < TIME '08:30'`. Columns of categories, which
plugins can give, are compared as text too; categories with a fixed order of their own keep that
order for *is greater than*, *is less than* and the others with "or equal to", and a value that is
not one of them stops the step.

**Filter rows by formula** keeps (or, with **Then**, removes) the rows for which a **Condition**
`*` is true, for example `[Net] >= 1000 AND [City] IN ('Hamburg', 'Köln')`. Use it for what **Filter
rows** can't say: comparing two columns, calculations, AND and OR together. A row where the
condition is empty counts as false. Formulas: [chapter 5](#5-formulas).

**Remove duplicates** removes rows that are equal in **Compare these columns (empty = all)**.
**Of rows that are equal, keep**: *the first*, *the last* or *none (remove all of them)*. The row
order stays. Example: compared by CustomerNo, the 200 orders become 7 rows, the first order of
each customer. For the latest order instead, **Sort** by Date *Descending* first.

**Skip the rest if a table is empty** ends the table at this step when **Which table** (*This
table (the data at this step)* or *Another table*) has no rows. The steps after it are skipped;
that is not an error. Put it before the exports, so a day without data writes nothing
([chapter 11](#11-days-without-data-and-a-daily-inbox)).

**Sort** sorts the rows by the columns in **Sort by**, each *Ascending (A→Z, 1→9)* or
*Descending (Z→A, 9→1)*. **Empty values last** (on) puts empty cells at the end. Text sorts as in
Excel: upper and lower case count the same, ä sorts with a, ß like ss. Rows with equal values
keep their order, so the demo's sort by Name, then Date (step 8) lists each customer's orders by
date.

Tip: numbers in a text column sort as text, so `12345` comes before `5000`. Change the column to a
number first (**Change type / format**).

**Check data** checks the table at this step, and stops the table or only warns when a check
fails. The data itself passes the step unchanged.

- **Checks**: one row per check. **Check**: *Number of rows*; **Must be**: *at least*, *at
  most*, *exactly* or *between*; **Number**, and for *between* the second number in **and**.
  *at least* `1` means that the table must not be empty. **+ Add** adds a check; the step checks
  all of them.
- **When a check fails**: *Stop the table* (the default) or *Only warn*.

A new step starts with one check, at least 1 row, and *Stop the table*. The step list then shows
"Check: at least 1 row, else stop".

- *Stop the table*: the step has an error, like a step that fails, and says what is wrong, for
  example "The table has no rows; it must have at least 100 rows". The steps after it are not
  calculated, so the table's exports and commands don't run, and the tables that use this table
  get the error too. A run fails: Run results show the message, and the command line ends with
  exit code 1 ([chapter 12](#exit-codes)).
- *Only warn*: the step shows the same text as a warning (orange), and so do Run results (the
  step is open there, and the first line counts the warnings) and the command line (with `!`).
  The data goes on, and a warning alone doesn't make a run fail.

When every check passes, the box at the top of the settings says so: "The check passed: the
table has 200 rows", or with two checks "All 2 checks passed: …". When several checks fail, the
message names each of them: "The table has 37 rows; it must have at least 100 rows and between
50 and 500 rows". What the step says:

| At this step, the table has | Check | Message |
|---|---|---|
| 200 rows | at least 100 rows | The check passed: the table has 200 rows |
| no rows | at least 100 rows | The table has no rows; it must have at least 100 rows |
| 37 rows | at least 100 rows | The table has 37 rows; it must have at least 100 rows |
| 25,000 rows | at most 10,000 rows | The table has 25,000 rows; it must have at most 10,000 rows |
| 7 rows | between 10 and 100 rows | The table has 7 rows; it must have between 10 and 100 rows |

An example: in the demo, *Orders* reads `orders.csv`, which has 200 orders. A **Check data** step
right after the import, as step 2, checks that the file has at least 100 and at most 10,000 rows:

![Check data after the import of the orders: at least 100 and at most 10,000 rows, else stop the table](guide/check-data-settings.png)

On a day when `orders.csv` has only its header row, the check stops *Orders*. Its exports don't
run, so `orders.xlsx` and `orders.csv` keep the data of the last good run. *Revenue by customer*,
which starts from *Orders*, gets the error too ("Table 'Orders' has an error: …"), and its export
doesn't run either:

![Run results on a day when orders.csv has only its header row: the check stopped Orders, and no export ran](guide/check-data-run.png)

Tips:

- Put the step before the exports, so that bad input never overwrites a good file: right after
  the import to check the input, or just before the exports to check what they would write. A
  check after an export comes too late: the export has already written its file.
- For a daily run ([chapter 12](#12-running-projects-on-a-schedule)), *at least* a number a bit
  below a quiet day stops the table when the input file is empty or suspiciously small, for
  example when another program wrote only half of it. Its exports, and those of the tables that
  use it, keep the files of the last good run; tables that don't use it still run. The run ends
  with exit code 1, so the Task Scheduler shows that it failed.
- *Only warn* is for things to look at that shouldn't stop the run, for example a file that is
  bigger than usual: *at most* `10000` with *Only warn*. **When a check fails** applies to all
  checks of the step: to stop for one check and only warn for another, use two steps.
- **Skip the rest if a table is empty** is for days when no data is normal, **Check data** for
  days when no data is a mistake. A folder import with **When there are no files**: **Skip the
  rest of the table** skips the steps after it, **Check data** too: a day without files is then no
  error. To make it one, leave **When there are no files** at **Stop with an error**
  ([chapter 11](#11-days-without-data-and-a-daily-inbox)).
- The check runs while you edit too: the step turns red (or orange) as soon as the data at it
  fails a check, before any run.

### Columns: names, order, types, pivot and unpivot

**Change type / format** converts columns to another type, or writes dates and numbers as
formatted text.

- **Columns**: rows of **Column**, **New type** (*Text*, *Whole number*, *Decimal number*,
  *Date*, *Date and time*, *True / false*) and **Format**.
- **Decimal separator in text**: *Comma: 1.234,56* or *Point: 1,234.56*, for reading and writing
  numbers as text.
- **Values that can't be converted**: *become empty (with a warning)* or *stop with an error*.

Formats use Excel's codes:

| Column holds | New type | Format | Result |
|---|---|---|---|
| the date 27 February 2026 | Text | `yyyy-mm-dd` | `2026-02-27` |
| the number 1484.42 | Text | `#,##0.00 €` | `1.484,42 €` |
| the whole number 1234 | Text | `00000` | `01234` |
| the text `20260131` | Date | `yyyymmdd` | 31 January 2026 |
| the text `31.12.25` | Date | (empty) | 31 December 2025 |
| the text `1.234,56` | Decimal number | | 1234.56 |
| the whole number 45658 | Date | | 1 January 2025 (Excel's day number) |
| the whole number 20260131 | Date | `yyyymmdd` | 31 January 2026 |
| the date-time 27 February 2026 08:30:00.5 | Text | (empty) | `27.02.2026 08:30:00.500` |
| the texts `ja`, `nein` | True / false | | true, false |

Without a format, common date formats are recognized; two-digit years are read as in Excel (00–29
are 20xx). Month names (`mmmm`) are English. A number becomes a date as Excel's day number, from 1
January of the year 1 to 31 December 9999 (2958465), in which 1 is 1900-01-01, as in Excel. Excel's
day 60, 1900-02-29, doesn't exist: it is a value that can't be converted, which becomes empty with a
warning or stops the step, as **Values that can't be converted** says: "Day: 1 value(s) could not be
converted to Date, e.g. '60.0' (now empty). Excel's day number 60 is 1900-02-29, a day that doesn't
exist (1900 was no leap year), although Excel counts it; with a fraction, such as 60.25, it is a
time of day on that day". With a format of digits only, such as `yyyymmdd`, `ddmmyyyy` or
`yyyymmddhhmmss`, the digits of a whole number are read with it, as those of a text: 20260131 is 31
January 2026, and a number that lost its leading zero gets it back (1012026 with `ddmmyyyy` is 1
January 2026). A text needs exactly the digits of such a format: the text `1012026` is no date of
`ddmmyyyy`. Each part needs all its digits there: `dd` and `mm`, not `d` and `m` (the step stops and
says so). With such a format, a number with decimal places becomes empty with a warning; so do a
number like 20260131 without one, NaN and infinity. The rows of the step are applied one after the
other, so a day number in a text column becomes a date with two rows: *Whole number*, then *Date*.

Without a format, dates become text as `31.12.2025` and date-times as `31.12.2025 08:30:00`, with
the fractions of a second of a value that has some (`31.12.2025 08:30:00.500`). A time keeps its
fractions of a second (`08:30:00.500`), and a time span becomes text such as `1d 2h 3m`, as
**Pivot** writes them. With a time in the format, such as `dd.mm.yyyy hh:mm`, dates are written at
midnight (`31.12.2025 00:00`), as in Excel. A number format such as `0.00`, or a format that writes
no part of a date, such as `00000` (or `hh:mm` for dates), stops the step with a message, for
example "When: the format '00000' writes no part of a date. Use codes such as dd.mm.yyyy
hh:mm:ss". Columns of lists and records can't become text.

- Times are written with the format too: `hh:mm` gives `08:30`, `h:mm AM/PM` `8:30 AM`. A format
  with a part of a date or a time zone stops the step: a time has none.
- Fractions of a second are written with `.000`, `.000000` or `.000000000`, or with a comma, `,000`,
  as Excel writes milliseconds with a decimal comma: `hh:mm:ss,000` gives `08:30:15,250`. Other
  numbers of digits, such as `,00` or `.0`, stop the step.
- Letters that are no codes stop the step, such as the codes of another language (`TT.MM.JJJJ`) or
  a word (`hh:mm Uhr`): "When: the format 'TT.MM.JJJJ' has letters that are no codes: T, J. Use
  codes such as dd.mm.yyyy hh:mm:ss, and put other text in quotes ("Uhr")". Write other text in
  quotes, `hh:mm "Uhr"`, or each letter after a backslash, `hh:mm \U\h\r`. The `T` between a date
  and a time, `yyyy-mm-ddThh:mm:ss`, is written as it is.

A warning names what failed, for example "Day: 1 value(s) could not be converted to Date, e.g. 'x'
(now empty)". *Whole number* rounds values with decimal places half away from zero (2.5 becomes 3,
-0.5 becomes -1, the text `1.000,5` becomes 1001), and says how many: "Amount: 2 value(s) were
rounded, e.g. '2.5', '-0.5': a whole number has no decimal places (Decimal number and Text keep
them)".

*Decimal number* keeps about 15 significant digits, and says how many values it rounded: "Amount:
2 value(s) were rounded, e.g. '12345678901234,5678', '12345678901234,5677': a decimal number keeps
about 15 digits (Text keeps them all)". All the digits count, also the decimal places. A number of
up to 15 digits, and one of 16 or 17 that a decimal number keeps, gives no warning. A number with an
exponent, such as `1,5e3`, is read with it. One beyond the decimal numbers, such as `1e400`, or so
close to 0 that a decimal number would make it 0, such as `1e-400`, stops the step, also with
*become empty (with a warning)*: its value would change ([chapter 15](#15-tafls-ranges-and-known-limits)).

*Date and time* and *Date* of a column with a time zone give its local time, as the grid shows it,
without the zone, and the date of that local time. Texts with digits below a microsecond, such as
`2026-01-01 08:30:15.123456789`, become date-times in nanoseconds, which reach from 1677 to 2262:
with such digits beyond those years, the step stops ("write at most 6 digits after the seconds").

**Keep, remove or reorder columns**: **Mode** *Keep only these columns, in this order*, *Remove
these columns* or *Move these columns to the front*, for the ticked **Columns** `*`. Before an
export, *Keep only…* makes sure the file always gets the same columns, even when the source gets
new ones.

**Rename columns** gives columns new names: rows of **Column** and **New name**. Each column has
one row: two rows that give one column two different names stop the step, "Rename, rows 1 and 3:
column 'Name' has two new names, 'Customer' and 'Client'. Give each column one row".

Rename early, right after the import: later steps use the new names. A step that still names the old
one stops with a hint, for example "Conditions, row 1 – Column: column 'Status' not found (did you
mean 'State'?)".

**Pivot** turns the values of one column into columns, like an Excel pivot table without totals.

- **Row keys (empty = one total row)**: one row for each combination of their values, in the
  order they first appear.
- **Column names from** `*`: each value of this column becomes a new column.
- **Values from** `*`: the values that fill the new columns.
- **Function**: how the values of the rows that meet in one cell are combined: *Sum* (the
  default), *Count values (not empty)*, *Average*, *Minimum*, *Maximum*, *First value* or *Last
  value*.
- **Order of the new columns**: *Sorted (A→Z, 1→9)* (the default) or *As they first appear*.

Example: sales by region and month, with **Row keys** Region, **Column names from** Month,
**Values from** Amount and *Sum*:

| Region | Month | Amount |
|---|---|---|
| North | 2026-01 | 10 |
| South | 2026-01 | 5 |
| North | 2026-02 | 7 |
| South | 2026-02 | 20 |
| North | 2026-01 | 1 |
| West | 2026-03 | 3 |

becomes

| Region | 2026-01 | 2026-02 | 2026-03 |
|---|---|---|---|
| North | 11 | 7 | |
| South | 5 | 20 | |
| West | | | 3 |

The two rows of North in 2026-01 are added up: 10 + 1. West has no rows in 2026-01 and 2026-02:
these cells stay empty, not 0. With *Count values (not empty)*, North has 2 in 2026-01. Without
row keys, the result is one total row: 16, 27 and 3.

- The new columns are named after the values, the same on every PC: text as it is, numbers as
  `1234` or `1.5` (`2`, not `2.0`; exact decimals with their decimal places, `2.00`), dates as
  `2025-12-31`, true/false as `true` and `false`. All empty values, also text with nothing but
  spaces, go into one column `(empty)`. A name that the table has already, such as the name of a
  row key, gets a number, and the box at the top of the settings says so: "Two columns would be
  named “Name”: the new one is named “Name (2)”". The number is never the name of another value:
  with the row key `Name` and the values `Name` and `Name (2)`, the value `Name (2)` keeps its
  column, and the value `Name` gets `Name (3)`. A value whose name is free always keeps it; the
  number of a renamed value can change with the values of the day. Values
  that differ only in spaces at the start or end, such as `Köln` and `Köln `, give two columns
  that look alike; the box says so too, and **Clean text** before the step makes them one.
- *Sorted (A→Z, 1→9)* sorts numbers by size (2 before 10), dates by time and text as **Sort**
  does, with `(empty)` last. *As they first appear* keeps the order of the rows, for values that
  don't sort well, such as month names: sort the table by date first.
- *Sum* needs a number column and *Average* a number or date column ("Sum needs a number column;
  “Amount” is text"). *Minimum* and *Maximum* can't compare lists and records (from Parquet
  files or plugins): "“Tags” holds list values, which Minimum can't compare". The other
  functions take any column. *Count values (not empty)* counts the
  values that are not empty; *First value* and *Last value* take the first and last value that is
  not empty. Here, as in **Aggregate**, text with nothing but spaces counts as a value. A sum of
  only empty values stays empty too.
- At most 1,000 new columns: a column with more distinct values, such as an order number or a
  date, stops the step with "… too many new columns (at most 1,000)". Group such values first,
  for example dates by month with a formula. The result has at most 50,000,000 cells (rows ×
  new columns): with many row keys, such as customer and day, fewer new columns fit.

In the picture, a table *Revenue by month* starts from the demo's *Orders*, sorts it by Month and
pivots City into columns, with the sum of Gross: one row per month, one column per city. An empty
cell is a month without orders from that city. The orders of customer 09999, who has no city
(see [Combine](#combine-merge-and-append-tables)), are in the column *(empty)*.

![Pivot: the revenue of each month, one column per city, and the column (empty) for the orders without a city](guide/pivot-result.png)

Tips:

- The rows come in the order their keys first appear: sort the table first, as in the picture,
  or sort the result.
- The new columns come from the data. On a day without orders from Kiel, there is no column
  *Kiel*, and a later step that names it stops with an error. On a day without rows, only the row
  key columns are left.
- **Unpivot** turns the new columns back into rows.

**Unpivot** turns columns into rows, the opposite of **Pivot**: each row becomes one row for each
chosen column, with the column's name in a new name column and its value in a new value column.
The other columns are repeated.

- **Turn into rows**: *These columns* (the ticked **Columns** `*`, in the order of the list) or
  *All columns except these* (all columns that are not ticked, in the order of the table).
- **New column for the names** `*` (`Column`): holds the name of the column each value comes
  from. **New column for the values** `*` (`Value`).
- **Leave out empty values** (off) leaves out the rows whose value is empty, also text with
  nothing but spaces. Off, each row gives one row for every column, also for an empty cell.

Example: *All columns except these* with Customer ticked, and the new columns Month and Amount:

| Customer | Jan | Feb | Mar |
|---|---|---|---|
| Huber KG | 100 | 80 | |
| Nord Logistik | 120 | | 95 |

becomes

| Customer | Month | Amount |
|---|---|---|
| Huber KG | Jan | 100 |
| Huber KG | Feb | 80 |
| Huber KG | Mar | |
| Nord Logistik | Jan | 120 |
| Nord Logistik | Feb | |
| Nord Logistik | Mar | 95 |

With **Leave out empty values**, the two rows without an amount are left out: 4 rows. The rows
keep their order, and the values of a row come in the order of the columns. The columns that stay
come first, then the two new ones.

The result has at most 250,000,000 cells (rows × columns). A bigger one stops the step before it
starts: "The result would have … cells (at most 250,000,000). Turn fewer columns into rows, or
remove columns or rows before this step." With **Leave out empty values**, cells without a value
don't count.

The value column keeps the type of the columns when they all have the same. A mix of whole and
decimal numbers becomes decimal numbers, a mix of whole numbers and exact decimals (from a
database's `decimal` or `money` column) becomes exact decimals, and a mix of dates and date-times
becomes date-times, as long as every value stays as it is. Whole numbers beyond
9,223,372,036,854,775,807 beside other whole numbers become exact decimals (up to 38 digits). Any
other mix, also decimal numbers with exact decimals, becomes text (numbers as `1.5`, exact
decimals as `2.00`, dates as `2025-12-31`), and the step says so, for example "“Value” is text:
the columns have different types (integer: Jan, Feb, Mar; date: Since)". So no value changes
without a message: a date never becomes a number, and true never becomes 1. A column whose values
are all empty doesn't count, whatever its type: an empty text column, as a CSV import gives it,
beside whole numbers leaves them whole numbers. With **Leave out empty values**, text with nothing
but spaces doesn't count either. Columns of categories (from plugins) count as text.

Tips:

- Reports from other programs often have a column per month. Unpivot them, and you can filter,
  aggregate and merge by month. *All columns except these* also turns the column of a new month
  into rows, without a change to the step.
- A new column can't have the name of a column that stays: "A column named “Customer” stays in
  the table: choose another name for the new column".

### Text: clean, replace and split

**Clean text** tidies up the chosen **Columns (empty = all text columns)**:

- **Remove spaces**: *at start and end* (default), *at the start*, *at the end*, *nowhere*.
- **Replace repeated spaces with one**, **Replace line breaks with a space** (both off).
- **Upper/lower case**: *keep*, *UPPER CASE*, *lower case*, *Title Case*.
- **Pad to length (0 = off)** with the **Padding character** (`0`): the number 1234 with length 5
  becomes the text `01234`.
- **Make empty text an empty value** (on): a cell left without text becomes an empty cell.

A chosen column that is not text becomes text, as **Pivot** and **Split column** write values
(`17`, not `17.0`; `2025-12-31 08:30:00`; `08:30:00.500`); columns of lists and records stop the
step.

Example: some of the demo's customer names have spaces at the start and end, and several spaces
in a row inside. With **Replace repeated spaces with one** (Customers, step 3), they become
`Müller GmbH` and `Bäckerei Weiß`. Note that *Title Case* makes `GmbH` into `Gmbh`.

**Replace** replaces values **In columns** `*`. **Find**: *Whole cell value*, *Text inside the
value* (every occurrence) or *Regular expression* (**Replace with** can use `$1`, `$2`, … for the
groups, `${name}` for a named group, and `$$` for a `$` sign). The rows of
**Replace** are pairs of **Find** and **Replace with**. **Upper/lower case matters** is on here,
unlike in **Filter rows**.

- *Whole cell value* `offen` → `open`, `storniert` → `cancelled` translates values.
- An empty **Find** finds empty cells: the demo's step 5 writes `(unknown customer)` where Name is
  empty. An empty **Replace with** makes cells empty.
- *Text inside the value* ` GmbH` → (nothing) removes it from the names.
- *Regular expression* `^(\d{2})\.(\d{2})\.(\d{4})$` → `$3-$2-$1` turns the text `27.02.2026`
  into `2026-02-27`.
- `$1_$2` is group 1, an underscore and group 2. A group that the expression doesn't have, such
  as `$3` with `^(\d{2})\.(\d{2})$`, stops the step with a message that names the group.
- A backslash is a normal character: `D:\Archiv\2026\$1` gives `D:\Archiv\2026\` and group 1.
  A backslash before the number of a group, such as `\1`, is the text `\1` too; the step warns
  that group 1 is written `$1`.

A column that is not text becomes text, as **Pivot** and **Split column** write values (`17`, not
`17.0`), unless *Whole cell value* finds and writes values that fit it in a column of numbers,
dates, date-times or true/false values: values of its type, and in a column of numbers other
numbers, as below. A typed number is read as in **Filter rows**: `1.000` is one thousand, `1,5`
and `1.5` are one and a half. A typed date-time in a column with a time zone is the local time of
that zone, as the grid shows it; a date-time parameter alone, such as `{Now}`, is the moment that
it holds, as in **Filter rows**. `today` and `now`, and the German `heute` and `jetzt`, are texts
here, unlike in **Filter rows** and **Fill empty values**: in **Find** or **Replace with**, they
make a column of dates or date-times text, with the warning "'Day' was converted to text because
'today' isn't a date", and such a **Find** finds no date.

- In a column of whole numbers, a typed whole number is read by the column's type, with all its
  digits. A **Replace with** that the type can't hold, such as 300 in a column of 0 to 255, gives
  the column the wider type that **Fill empty values** gives it, and a number with decimal places,
  such as `1,5`, or NaN or infinity gives it decimal numbers, as **Fill** does. Where they can't
  keep the number, the step stops: "Replace with: '1234567890123456.78' doesn't fit column 'A':
  with it the column holds decimal numbers, which keep about 15 digits, so it would become
  1234567890123456.8". So does a number beyond the decimal numbers or too close to 0 for them,
  such as `1e400` or `1e-400`, and so do whole numbers in the column that decimal numbers can't
  keep: "Replace with: '1,5' doesn't fit column 'A': with it the column holds decimal numbers,
  which keep about 15 digits, but it has longer whole numbers (e.g. 9007199254740993 would
  become 9007199254740992)".
- In a column of exact decimals, a number with more digits before or after the decimal point than
  the column has, such as `123456789012` or `1,005` in a column of 10 digits with 2 decimal places,
  gives the column those digits, as **Fill empty values** does. Where the number, or a value of the
  column with the new decimal places, would need more than 38 digits, the step stops, and so do
  NaN and infinity: "Replace with: 'NaN' doesn't fit column 'A': an exact decimal holds no NaN or
  infinity (a decimal number does)".
- Such a number changes the column's type, or stops the step, only when a cell gets it, and a
  **Find** that is such a number, such as `1,5` in a column of whole numbers, finds no cell and
  keeps the column's type. In a column of whole numbers, a **Replace with** beyond the decimal
  numbers or too close to 0 for them, such as `1e400` or `1e-400`, stops the step also when no
  cell gets it.
- A **Find** that is a value of the column's type finds its cells also where a **Replace with**
  that is no such value makes the column text: `1` → `abc` replaces the cell 1.00 in a column of
  exact decimals with 2 decimal places, `1,5` → `abc` the cell 1.5 in a column of decimal numbers,
  `1.1.2026` → `abc` the date 2026-01-01, and `TRUE` → `abc` the value true. A column of times
  always becomes text, and a typed time finds its cells: `8:30` → `abc` replaces 08:30:00. A time
  span is found by the text of its cell, such as `1h`.
- In a column of date-times with a time zone, a **Find** of a local time that a clock change
  repeats or skips stops the step also where the column becomes text, and so does the cell's own
  text of such a time, such as `2026-10-25 02:30:00` in Europe/Berlin
  ([Common messages](#common-messages)). In a column of date-times without a time zone, a **Find**
  with a time zone, such as `2026-01-01T08:30:00Z`, stops the step also where the column becomes
  text.
- In a column that is neither text nor binary values, a **Find** of only spaces finds the empty
  cells, as an empty **Find** does, also where the column becomes text. In a column of binary
  values, it finds only the cells of that text.
- In a column of date-times, a **Find** with more digits than the column holds finds no cell, and
  a **Replace with** with such digits, such as `{Now}` in a column of milliseconds, makes the
  column's unit finer, as **Fill empty values** does, so that the new value keeps its digits.
  Only a column in which a cell gets the new value changes.

![Replace: empty names become (unknown customer)](guide/replace-settings.png)

**Split column** splits the text of a **Column** `*` at a separator, into columns or into rows.

- **Into**: *Columns: one new column per part* (the default) or *Rows: one row per part*.
- **Separator**: *Comma ,* (the default), *Semicolon ;*, *Space*, *Tab*, *Line break*, or *Other
  text* with the **Separator text** `*`, for example `/` or `-` (as it is, not a pattern). With
  *Space*, several spaces in a row are one separator. *Line break* splits a cell with several
  lines into its lines.
- **Remove spaces around the parts** (on).
- Into columns: **New columns (one per part)**, a name for each new column. An empty name (it
  shows *automatic*) gives *Name 1*, *Name 2*, … after the column. **Keep the original column**
  (off) keeps the column, with the new columns right after it.

Example into columns: **Column** Name, **Separator** *Comma ,*, and **New columns** Last name and
First name:

| No | Name |
|---|---|
| 1 | Müller, Hans |
| 2 | Schmidt, Anna, Dr. |
| 3 | Weiß |

becomes

| No | Last name | First name |
|---|---|---|
| 1 | Müller | Hans |
| 2 | Schmidt | Anna, Dr. |
| 3 | Weiß | |

The new columns take the place of Name. There are as many parts as new columns: missing parts stay
empty, and the last column gets the rest of the text as it is, with its own spaces and line
breaks. The box at the top of the settings then
says so: "1 value has more parts than there are new columns: the last column has the rest, e.g.
“Schmidt, Anna, Dr.”". With a third row in **New columns**, Dr. gets a column of its own.

Example into rows: **Column** Products, **Separator** *Semicolon ;*:

| OrderNo | Products |
|---|---|
| 10001 | Bread;Cake;Coffee |
| 10002 | Tea |

becomes

| OrderNo | Products |
|---|---|
| 10001 | Bread |
| 10001 | Cake |
| 10001 | Coffee |
| 10002 | Tea |

The column keeps its name and place, and the other columns are repeated. Empty parts are left
out: `Bread;;Cake` gives two rows. A value without any part, such as an empty cell, keeps one row
with an empty value, so no row is lost.

The parts are text, and a part with nothing but spaces is empty. A column that is not text is
turned into text first, as **Pivot** names its columns: a date splits as `2026-02-27`, so *Other
text* `-` and three new columns give 2026, 02 and 27, and a date-time as
`2026-02-27 08:30:00`, so *Space* gives the date and the time. **Change type / format** makes
numbers or dates of the parts.

Tips:

- Codes such as `DE-2026-0017` split with *Other text* `-` into DE, 2026 and 0017: the parts are
  text, so the leading zeros stay.
- A new column can't have the name of a column the table has already: "New columns, row 1: the
  table has a column named “No” already. Give the new column another name."

### Calculate: formulas, numbers and totals

**Aggregate** groups rows with equal values and calculates one row per group, like `GROUP BY` in
SQL.

- **Group by (empty = one total row)**.
- **Calculate**: rows of **Function**, **Column** and **Result name (empty = automatic)**.
  Functions: *Sum*, *Average*, *Minimum*, *Maximum*, *Median*, *Count values (not empty)*, *Count
  distinct values*, *Count rows*, *First value*, *Last value*, *Join texts* (with the **Separator
  for 'Join texts'**).

Without a result name, a column is named like *Sum of Net*. Groups come in the order they first
occur. A *Sum* of only empty values is empty, as in SQL and in **Pivot**: a group whose values are
all empty gets an empty cell, not 0. Example: the demo's *Revenue by customer* (step 2) groups by
Name and City: *Sum* of Gross as `Revenue`, *Count rows* as `Orders`, *Maximum* of Date as
`Last order`. *Join texts* of OrderNo puts the order numbers of a group into one cell:
`10037, 10074, 10111, …`. Values that are not text are joined as **Pivot** and **Split column**
write them: `2`, not `2.0`; `08:30:00.500`; `2025-12-31 08:30:00`.

Tip: to keep every row and add the group's total to it, use a window function in **Calculate
columns** instead: `SUM([Net]) OVER (PARTITION BY [CustomerNo])`.

**Calculate columns** adds columns calculated with formulas: one card per column with **Column
name** and **Formula**, at most 1,000 in one step. A column that exists already is replaced in its
place; each formula can use the columns of the cards above it. The demo's step 6 calculates Gross,
Month and Size.
Formulas: [chapter 5](#5-formulas).

**Number rows** adds a running number in the **New column** `*` (`No`).

- **Numbering**: *Number the rows: 1, 2, 3, …* (with **Groups (columns)**, the numbers start again
  for each group, like `ROW_NUMBER()` in SQL) or *Number the groups: equal values get the same
  number* (each combination of the group columns gets one number, like `DENSE_RANK()`).
- **In this order (empty = current row order)**, **Start at** (`1`) and **Step** (`1`).

The rows stay where they are; only the numbers follow the order. With *Number the groups*, the
**New column** can be one of the group columns: the numbers replace it in its place. Another
column of that name is replaced too, and the numbers come after the other columns. The demo's
step 7 numbers each customer's orders by date: 1 for the first order, 2 for the second, and so on.

![Number rows: the orders of each customer numbered by date](guide/number-rows-settings.png)

### Combine: merge and append tables

**Append other tables** adds the rows of the ticked **Tables to append below this one** `*` below
this table. **Columns**: *All columns of all tables (missing values stay empty)* or *Only the
columns of this table*. Columns are matched by name. A column with different types in the tables
gets a type that holds every value, as in **Unpivot**: whole and decimal numbers become decimal
numbers, dates and date-times date-times. Any other mix becomes text, the same on every PC, as
**Unpivot** writes it (`2025-12-31`, `2.5`; binary values whose bytes are all text as that text),
and the step warns: "“Amount” is text: it has different types in the tables (integer, text)". A
table in which the column has only empty values doesn't count. Lists and records (from Parquet
files or plugins) can't be in one column with other values: the step stops and says so. A table
named twice, as only a project file written by hand or by a program can have it, has its rows
appended twice, and the step warns.

**Merge with another table** adds columns from another table, or keeps rows, by matching key
columns: a lookup as in Excel, or a join as in SQL.

- **Other table** `*`, and **Match rows where**: rows of **Column in this table** and **equals
  column in the other table** (with several rows, all must be equal).
- **Merge type**: see the table.
- **Columns to add (empty = all)**.
- **If several rows of the other table match** (joins only): *Use all of them, rows repeat (like
  SQL)* or *Use only the first one*.
- **Suffix for column names that exist already** (` (2)`), for example *City (2)*.

What each type does with the demo's 156 orders (after step 3) and its 6 customers; the 4 orders of
customer 09999 have no match:

| Merge type | What it does | Rows |
|---|---|---|
| *Lookup (first match, row count stays)* | adds the columns of the first match; rows without one get empty cells | 156 |
| *Left join (all rows of this table)* | like `LEFT JOIN`: a row repeats when several rows match | 156 |
| *Inner join (only rows with a match)* | only rows with a match | 152 |
| *Full join (all rows of both tables)* | also rows of the other table without a match | 156 |
| *Keep rows with a match* | filters, adds no columns | 152 |
| *Keep rows without a match* | filters, adds no columns | 4 |

*Lookup* and *Left join* differ when the other table has a key twice: with customer 00017 listed
twice, *Lookup* keeps 156 rows, *Left join* gives 172 (each order of 00017 twice).

The step says how many rows matched, in the box at the top of its settings and in Run results.
For the demo's lookup: "152 of 156 rows matched, 4 without a match: 09999". It names up to three
keys of the rows without a match, and how many more there are ("09999, 01234, 05555 and 17
more"), so a wrong key column or missing master data shows at once. The other merge types say it
in their own words, for example *Inner join* "152 of 156 rows matched; 4 without a match were
left out: 09999", and *Keep rows without a match* "4 of 156 rows without a match were kept; 152
matched and were left out". A *Full join* also counts the rows of the other table that it added,
also when this table has no rows. A key of several columns is shown as "(09999, North)".

![Merge with another table: 152 of 156 rows matched, and the key of the 4 without a match](guide/merge-message.png)

Tips: empty keys never match. A number key and a text key are compared as text, as **Pivot** and
**Split column** write values (with a warning such as "'Customer' (integer) and 'CustNo' (text)
are compared as text"): the decimal number 17.0 matches the text `17`, not `17.0`, but the number
17 doesn't match the text `00017`: keep such keys as text. To match texts such as `2.0`, as some
programs write decimal numbers, first make the text column a decimal number with
**Change type / format**: then the keys are compared as numbers. Whole numbers or exact decimals
against decimal numbers are compared as decimal numbers, which keep about 15 digits: when a key has
more, the step stops, as `9007199254740993` would match `9007199254740992`; make both keys whole
numbers (for a key with decimal places, such as `12345678901234567.25`: both text), or both text. A
date-time is compared as `2025-12-31 08:30:00`, with fractions of a second only when it has some,
and with a time zone as its local time. A date, or a date-time without a time zone, against a
date-time with a time zone is compared with the local time of that zone, as the grid shows it; keys
in nanoseconds are compared in nanoseconds. Lists and records match only keys of exactly their own
type: against another key, also a record with other fields, the step stops. *Keep rows without a
match* finds missing master data, for example orders of unknown customers.

### Export: files and databases

Each export to a file or a database table has **Don't export an empty table** (off): when the table
has no rows, the target stays as it is, and the step says "Not exported: the table is empty". A CSV
or Excel file is replaced only when the new one is complete.

**Export to CSV / text file** writes a delimited text **File** `*`.

- **Delimiter** (*Semicolon ;*; also *Comma ,*, *Tab* and *Pipe |*), **Encoding** (*UTF-8 with BOM
  (Excel opens it correctly)*; also *UTF-8* and *Windows (ANSI)*) and **Decimal separator** (*Comma:
  1234,56*).
- **Date format** (`dd.mm.yyyy`) and **Date-time format** (`dd.mm.yyyy hh:mm:ss`).
- **Write column names** (on), **Put every value in quotes** (off).

The defaults give `10001;01001;27.02.2026;82,03;geliefert`, which Excel opens directly with German
regional settings. For a program that wants `2026-02-27` and `82.03`, choose *Point: 1234.56* and
`yyyy-mm-dd`. Decimal numbers get at most 15 significant digits, as in Excel. Times keep their
fractions of a second (`08:30:00.500`), and time spans are written as text (`1d 2h 3m`), as
**Pivot** writes them. A CSV file can't hold lists or records: the export stops and names such
columns.

The formats are those of **Change type / format**: fractions of a second as `.000` or `,000`,
other text in quotes or after a backslash. A format with letters that are no codes, or without any
code (`General`), stops the export, and so does a **Date format** with a time of day: "Date format
'dd.mm.yyyy,000' can't write a date: a date has no time of day and no fractions of a second (the
date-time format writes those). Use codes such as dd.mm.yyyy". A **Date-time format** with a time
zone (`%Z`, `%z`, `%+`) stops at a column of date-times without one. The export looks at a format
when the table has a column of its type, also an empty one.

A CSV file is for programs. Tafl writes every value as it is, and a spreadsheet program that opens
the file can read a cell that starts with `=` as a formula, also when the text comes from outside,
for example from a web form. For a file that people open, use **Export to Excel file**: there, text
stays text.

**Export to Excel file** writes an `.xlsx` **File** `*` with a **Sheet name**, as an Excel table:
**If the file exists** (*Replace the whole file* or *Replace only this sheet, keep the other
sheets*), header and table style, and formats for dates and numbers, also for single columns.
Text stays text, exactly as it is: `=1+1` is no formula, and a column of web addresses is not
clickable in the file. Details: [chapter 9](#export-a-formatted-excel-file).

**Export to database** writes into a table of a **Connection**: add the rows, replace them all or
those with the same key values, update, or delete, in one transaction. Details:
[chapter 8](#write-into-a-database-table).

**Run SQL command** (in the **Export** menu) runs **SQL** on a **Connection** when the project
runs, for example `EXEC dbo.RefreshReport` after an export, in one transaction
([chapter 8](#run-sql-when-the-project-runs)).

### Files: copy, move, rename and delete

**Copy files**, **Move files** and **Delete files** take their files from:

- **Which files**: *Listed in a column* (the default) or *All files this table's import read*
  (every file that the table's first step, an import of all files of a folder, read; also files
  with only a header row).
- **Column with the files** `*`: full paths (e.g. *Full path* of **Files in a folder**), or paths
  below the folder in **Paths in the column are below** (empty = the project's folder).
- **If a file doesn't exist**: *Stop with an error* or *Skip it*.

**Copy files** and **Move files** put the files **To folder** `*` (created when needed).
**Keep the subfolders of the paths** (off): `2026\02\orders.csv` goes to
`<folder>\2026\02\orders.csv` instead of `<folder>\orders.csv`. **If a file of that name is
there already**: *Keep both: name (2).csv*, *Replace it*, *Leave it, skip this file* or *Stop with
an error*.

**Rename files** gives the files in **Column with the files** the names in **Column with the new
names** `*`; they stay in their folder. Calculate the names first, for example `REPLACE([File],
'.csv', '.done')`. **If a file of that name is there already** has the same choices as for
**Copy files**.

**Delete files**: **Delete** *To the Recycle Bin (can be restored)* or *For good (can't be
undone)*.

**Create folder** creates a **Folder** `*` with the folders above it.

All files are checked before the first one is changed: a missing file (unless you chose *Skip
it*) or a name that Windows doesn't allow stops the step with nothing changed. The daily inbox in
[chapter 11](#11-days-without-data-and-a-daily-inbox) moves the files it has loaded to an
archive.

## 5. Formulas

Formulas calculate new columns in **Calculate columns**, decide which rows **Filter rows by
formula** keeps, and can give a parameter its value ([chapter 7](#7-parameters)). A formula is
written once and calculated for every row, like an Excel formula filled down a column. It is a
SQL expression, as in a `SELECT`, in the dialect of DuckDB, the database engine inside Tafl. A
formula can only use the data of its step: no files, network or databases.

### Writing a formula

- **Columns** in square brackets: `[Net]`, `[Order of customer]` (needed for names with spaces).
- **Texts** in single quotes: `'large'`; a quote inside is doubled: `'O''Brien'`.
- **Numbers** with a decimal point and no thousands separators: `1000.50`.
- **Dates**: `DATE '2026-01-31'`, or compare a date column with a text in this form:
  `[Date] > '2026-01-31'`.
- **Empty values** are `NULL`: test them with `[City] IS NULL` (`= NULL` is never true).
- **Operators**: `+ - * /`, `=`, `<>`, `<`, `>=`, `AND`, `OR`, `NOT`, `IN ('Hamburg', 'Köln')`,
  `BETWEEN 500 AND 1000`, `LIKE '%GmbH%'`.
- **Comments**: `-- to the end of the line` and `/* … */`. **Parameters**: `{Month}`.

Watch out:

- Texts are compared case-sensitively: `[Status] = 'OFFEN'` is false for `offen`. Write
  `LOWER([Status]) = 'offen'`.
- Join texts with `||` or `CONCAT`, not `+`. `[First] || ' ' || [Last]` is empty when a part is
  empty; `CONCAT([First], ' ', [Last])` treats empty parts as empty text.
- `/` always gives a decimal number (`7 / 2` is 3.5). `//` divides whole numbers without the
  remainder (`7 // 2` is 3, `-7 // 2` is -3); with a decimal number or an exact decimal (from a
  database or a Parquet file) it divides as `/` does, also when the values have no decimal places
  (`[Amount] // 2` of an exact 7 is 3.5): write `FLOOR([Amount] / 2)` there, or
  `TRUNC([Amount] / 2)` to round toward zero as `//` does. Dividing by zero gives ∞:
  `[Net] / NULLIF([Quantity], 0)` gives an empty value instead.
- Names of days and months are English: `DAYNAME([Date])` gives `Monday`, `MONTHNAME([Date])`
  `November`, and `STRFTIME([Date], '%A, %d. %B %Y')` `Monday, 09. November 2026`. For German
  names, take them from a list by the number of the day or the month:
  `LIST_EXTRACT(LIST_VALUE('Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag',
  'Sonntag'), ISODOW([Date]))` (`ISODOW` is 1 for Monday) and `LIST_EXTRACT(LIST_VALUE('Januar',
  'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November',
  'Dezember'), MONTH([Date]))`. An empty date gives an empty name. Write `LIST_VALUE(…)`, not
  `['Montag', …]`: square brackets name a column.
- A date-time typed in a formula, such as `[Ordered] = '2026-01-01 08:30'`, is read in this PC's
  time zone, not in the column's. In a column with another time zone it is another moment than
  the grid shows: on a PC in Berlin it finds 07:30 in a column in UTC, not 08:30. A time that a
  clock change skips or repeats in this PC's zone gets no message: on a PC in Berlin,
  `'2026-03-29 02:30'` is read as 03:30, and `'2026-10-25 02:30'` as the second of the two
  times. To be exact, write the offset: `[Ordered] = '2026-01-01 08:30:00+00:00'` is 08:30 in
  UTC, and `'2026-10-25 02:30:00+02:00'` the first 02:30 in Berlin. A column without a time zone
  compares the date and time as they are. **Calculate columns** and **Filter rows by formula** warn
  when a formula has such a text and reads a column of another time zone, in which the text is
  another moment: "[Ordered] is in the time zone UTC, but the formula reads '2026-01-01 08:30' in
  this PC's time zone (Europe/Berlin): another moment than the grid shows. For the time in
  [Ordered], write it with the offset, e.g. '2026-01-01 08:30:00+00:00'".

### Common formulas

| Formula | What it gives |
|---|---|
| `ROUND([Net] * 1.19, 2)` | rounded to 2 decimals: 82.03 gives 97.62 |
| `IIF([Net] >= 1000, 'large', 'normal')` | one of two values |
| `CASE WHEN [Net] >= 2000 THEN 'large' WHEN [Net] >= 500 THEN 'medium' ELSE 'small' END` | the value of the first true condition |
| `ISNULL([City], '-')`, `COALESCE([Phone], [Mobile], '-')` | a value for empty cells |
| `UPPER([Name])`, `TRIM([Name])`, `LEFT([CustomerNo], 2)`, `LEN([Name])` | text |
| `REPLACE([Name], ' GmbH', '')` | the text without ` GmbH` |
| `YEAR([Date])`, `MONTH([Date])` | parts of a date, as numbers |
| `STRFTIME([Date], '%Y-%m')` | the date as text, `2026-02` (`'%d.%m.%Y'` gives `27.02.2026`) |
| `[Date] + 30` | the date 30 days later |
| `LAST_DAY([Date])` | the last day of the month |
| `[Date] + INTERVAL 1 MONTH` | a month later, as a date-time (`CAST(… AS DATE)` for a date) |
| `TODAY() - [Date]` | the days since the date |
| `CAST([OrderNo] AS VARCHAR)` | the value as text; `TRY_CAST` gives empty where it doesn't fit |
| `[Net] / SUM([Net]) OVER ()` | the row's share of the total |
| `SUM([Net]) OVER (PARTITION BY [CustomerNo])` | the customer's total in each of its rows |
| `AVG([Net]) OVER (ORDER BY [Date] ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)` | the average of the row and the 2 rows before it (SUM: the moving sum) |
| `100.0 * ([Net] - LAG([Net]) OVER (ORDER BY [Date])) / NULLIF(LAG([Net]) OVER (ORDER BY [Date]), 0)` | the change from the row before in percent: 25 for 80 after 64; empty in the first row and after a 0 |

The last four are window functions: they look at all rows of the step. A total without `OVER`,
such as `SUM([Net])`, doesn't work in a column formula; for one row per group, use **Aggregate**.
From SQL Server, `IIF`, `ISNULL`, `LEN`, `GETDATE()` and `CHARINDEX` work as there.

### The line under the formula

While you type, the line under the formula shows what it gives on the data going into the step
(the first 1,000 rows). For a column, it shows the type and the first values, for example
`→ number: 97.62, 435.6, 1766.46, … · no errors in all 156 rows`
([Calculate a column](#calculate-a-column) in chapter 2 has a picture). For a condition, it shows
how many rows it keeps: `[Net] >= 1000 AND [City] IN ('Hamburg', 'Köln')` gives
`→ true for 30, false for 123, empty for 3 (counts as false) of all 156 rows` (see the picture
below).

A mistake turns the line red and is underlined in the formula. Click the line to select the
mistake; a link like **Write [Net]** corrects it with one click. Nothing is applied before you
press Enter or leave the field (Shift+Enter starts a new line). Columns, functions, texts, numbers
and comments have their own colors, a `[column]` the step doesn't have is red, and the bracket
matching the one at the cursor is marked.

![A misspelled column: the mistake is underlined, and Write [Net] corrects it with one click](guide/formula-mistake.png)

![Filter rows by formula: the line under the condition says how many rows it keeps](guide/filter-formula-line.png)

### Suggestions while you type

Type `[` (or click **[ ]**) for a list of the columns with their types; in **Calculate columns**
also the columns of the cards above (*number (row 1)*). After two letters of a word, the list
offers functions, keywords and columns, with a line about the selected function. `{` lists the
parameters with their values. Ctrl+Space opens the list at any time; Enter, Tab or a click writes
the entry in, Esc closes the list.

![Typing \[ in a formula lists the columns with their types](guide/formula-suggestions.png)

### Formula functions (F1)

**Help → Formula functions** (F1), or **ƒx** next to a formula, lists every function with what it
does, how it is written and an example, in categories from *Conditions* to *More from DuckDB*.
Search by name or by what it does: `month` finds MONTH, MONTHNAME and LAST_DAY. Names from SQL
Server and spreadsheets find what to use instead: `DATEADD` finds `+ INTERVAL`, `EOMONTH` finds
LAST_DAY. **Insert into the formula** (or Enter, or a double-click) writes the function into the
formula field you used last, around selected text if there is any. **Copy the example** copies the
example. The window stays open beside the app; Esc closes it.

![Formula functions (F1): search for month, with what MONTH does and an example](guide/functions-window.png)

### The formula window for long formulas (F2)

For long formulas, press F2 in a formula field or click **⤢**. The formula window has a big
editor, the tabs **Columns** (double-click or Enter inserts a column) and **Functions**, and below
the editor the result on the first rows, next to the columns the formula uses. Enter starts a new
line, Ctrl+Enter or **Apply** applies, Esc cancels (twice after a change). In the tables list,
F2 renames the table instead.

![The formula window (F2): columns, the formula, and its result on the first rows](guide/formula-window.png)

### Common formula mistakes

The line under the formula says what is wrong. A step whose formula is wrong stops with the same
message and the column's name, for example "Formula error in [Gross]: column [Nett] not found (did
you mean [Net]?)".

- `[Name] + ' GmbH'`: "[Name] holds text: to join text use || or CONCAT(); to add numbers, change
  its type to a number before this step, or write CAST([Name] AS DOUBLE)".
- `QUARTER([Date])`, `STRFTIME([Date], '%Y')` or `[Date] > DATE '2025-01-01'` on a column of
  text: "QUARTER needs a date, but [Date] holds text: change its type to a date before this step,
  or write CAST([Date] AS DATE)". **Change type / format** reads dates such as 31.12.2025; CAST
  needs 2025-12-31.
- `[Time] > TIME '12:00:00'` on a column whose times have digits below a microsecond: "[Time]
  holds times with nanoseconds, which a formula compares with a time only by = and IN: write
  CAST([Time] AS TIME), or a time as TIME_NS '12:00:00'". Other times of day are compared with
  `TIME '12:00:00'` and get an interval, as in `[Time] + INTERVAL 1 HOUR`.
- `[Status] = "offen"`: "Column [offen] not found": double quotes are for names; texts need single
  quotes.
- `[Net] * 1,19`: "The result is a structure of several values. …": the comma separates values.
  Write `1.19`, and `1000.50` instead of `1.000,50`.
- `ROUND([Net] * 1.19, 2`: "A ) is missing".
- `TODAY`: "TODAY is a function: write TODAY()".
- `DATEADD(day, 3, [Date])`: "There is no function DATEADD: add an interval instead: [Date] +
  INTERVAL 3 DAY (or MONTH, YEAR)". `EOMONTH` and `CONVERT` get such hints too.
- `STDEV.S([Amount])`: "there is no function STDEV.S: use STDDEV_SAMP([Value])". Spreadsheet names
  with a point don't exist in formulas: STDDEV_SAMP, STDDEV_POP, VAR_SAMP and VAR_POP are their
  names.
- `SUM([Net])`: "The formula must give one value per row. For totals use the Aggregate action, or
  a window function such as SUM([Amount]) OVER ()."
- `[Net] * 2` as a condition: "The condition must be true or false for every row, e.g. [Amount] >
  100 (this formula gives a number)".
- `[Total] * [Total]`, where Total is a sum of 20 digits or more, such as
  18,000,000,000,000,000,007: "the result needs more than 38 digits, decimal places included, more
  than an exact number holds. For a decimal number (about 15 digits) write CAST(... AS DOUBLE)".
  Such a sum keeps all its digits as an exact decimal. For a decimal number, write
  `CAST([Total] AS DOUBLE) * [Total]`. A window sum such as `SUM([Total]) OVER ()` stops with this
  message too when the sum needs more than 38 digits with the decimal places that its values use.
  A sum that fits only with those places, not with the column's own, becomes a decimal number,
  which keeps about 15 digits. Two exact decimals with other decimal
  places, such as a whole number of 23 digits and a rate with 18 decimal places, are compared and
  added with the decimal places their values use (then `CAST([Rate] AS VARCHAR)` shows only those
  decimal places too); only when these need more than 38 digits together does the formula stop
  with this message.
- A formula on exact decimals with decimal places (amounts from a database or a Parquet file)
  gives a decimal number, which keeps about 15 digits. When values lose digits that way,
  **Calculate columns** warns: "[Net]: 2 value(s) were rounded, e.g. 12345678901234.5678 to
  12345678901234.568: …". `CAST([Amount] AS VARCHAR)` keeps all the digits, as text;
  `CAST(… AS DECIMAL(38, 4))` doesn't: its result is a decimal number too. A division or a
  function such as ROUND on exact decimals calculates with decimal numbers too; when values of
  more than 15 digits are read that way, the warning names the column: "1 value(s) of [A] may lose
  digits, e.g. 12345678901234567.89 would become 12345678901234568: where the formula calculates
  with them, it does so as decimal numbers, which keep about 15 digits".
- `SUM([Day]) OVER ()` on a column of dates: "SUM needs numbers, but [Day] holds dates".
  `[Day] > 5`: "[Day] holds dates, which can't be compared with a whole number: compare it with a
  date, such as DATE '2025-12-31'". `COALESCE([Day], 1)`: "COALESCE gets a date and a whole number,
  which can't be mixed: write its values in one type (CAST(... AS VARCHAR) makes any value text)".
- `[Name] = 1` on a column of text: "[Name] holds texts that are not whole numbers, such as 'Huber
  KG', but the formula uses its values as whole numbers: change its type before this step, or write
  TRY_CAST([Name] AS BIGINT), which makes such texts empty".
- `[Count] * 4` with a result beyond 9,223,372,036,854,775,807: "the result is beyond the whole
  numbers of its type, BIGINT, which go up to 9,223,372,036,854,775,807. For bigger whole numbers
  write CAST(... AS HUGEINT), for a decimal number (about 15 digits) CAST(... AS DOUBLE)".
- A date beyond the year 9999, such as `DATE '9999-12-31' + 1`, a number written with more than 38
  digits, the time `TIME '24:00:00'`, a formula of more than 1,000,000 characters and one nested
  more than 800 levels deep stop the formula with a message that says so: they are outside the
  ranges that Tafl takes in ([chapter 15](#15-tafls-ranges-and-known-limits)).

## 6. The project map and groups

The table view shows one table at a time. The project map shows all tables at once, and how
they use each other. It is a full workspace: next to the map are the steps, settings and data of
the selected table, so you can build a whole project from here.

### Open the project map

Click **Map** in the toolbar, or press Ctrl+2. **Tables** (Ctrl+1) takes you back.

The map fills the top left. The selected table's steps and step settings are on the right, the
data after the selected step is below the map. Click a box to select its table, then work with
its steps as in the table view. While the map is shown, Tafl calculates every table, so each box
shows whether its table works.

![The project map of the demo: three tables and the arrows between them](guide/map-overview.png)

### Read the map

Every table is a box:

- The header has the table's name and the size of its result, for example `156 × 11`, or a word
  instead: **off**, **skipped**, **incomplete**, **waiting**, **error**. The stripe on the left
  has the status color, as in the table view.
- The numbered rows are the steps that matter for the map: the first step, every step that uses
  another table, and the exports and commands. The steps between them are counted, for example
  `⋯ 4 steps`.
- A row that reads from outside the project, an import, ends with **in**; a row that writes or
  changes something outside, an export or a command, ends with **out**. Each has its own color,
  so you see at a glance where data comes in and where it goes out.

![The boxes of the demo on the map: name, size and the steps that matter, imports marked in and exports out, with arrows to the steps that use a table](guide/map-boxes.png)

An arrow runs from a table to the step that uses it (**Start from another table**, **Merge with
another table**, **Append other tables**). In the demo, an arrow runs from *Customers* to step 4
of *Orders* (Lookup Customers on CustomerNo), and one from *Orders* to step 1 of *Revenue by
customer*. The arrows of the selected table are blue. A dashed arrow belongs to a step that is
turned off; tables that are off or skipped are drawn pale. Point at a box, a row or an arrow for
a tooltip with more.

To move around, drag the empty background; Ctrl + mouse wheel zooms; **Show all** (or the key 0)
fits the whole project into the window, also when the window changes size later, until you zoom,
move the map or drag a box. Drag boxes to arrange them by hand: the arrangement is
saved with the project, and what is in the way moves down, so boxes never pile up. **Arrange
automatically** puts the tables back in columns from left to right, in the order the data flows,
and fits the map into the window as when the project opens.

### Connect tables on the map

Instead of adding a merge or append step by hand, drag one table onto another:

1. Point at the ● on the right edge of the header of the table you want to use. The cursor
    becomes a cross.
2. Drag it onto the table that should use it, and let go.
3. Choose from the menu: **Lookup: add columns (first match)**, **Left join**, **Inner join**,
    **Full join**, **Append its rows below**, **Keep rows with a match** or **Keep rows without a
    match** ([chapter 4](#combine-merge-and-append-tables) explains them).
4. The step is added to the table you dropped on, before its exports, and its settings show on
    the right. Check them.

The status bar says what was added, for example "Added step 5 to “Revenue by customer”: Lookup
Customers on Name". As the matching column, Tafl takes a column that both tables have,
preferring names like CustomerNo, ID or Code: check that it is the right one. Without a column in
common, the message ends with "choose the matching columns on the right", and the step stays
*incomplete* until you do.

Dropped on an empty spot, the ● gives a new table that starts from the dragged one, named for
example "Orders (derived)".

![Dropping one table onto another asks how to use it: lookup, join, append or keep rows](guide/map-connect-menu.png)

### Arrows and boxes

- **Click an arrow** to select the step it ends at; double-click it to open that step in the table
  view. Right-click it for **Edit this step**, **Turn step off** and **Delete step** (or select it
  and press Del).
- **Double-click a box** to open its table in the table view, or one of its rows to open that
  step.
- **Select several boxes** with Ctrl+click, or hold Shift and drag a rectangle around them.
- **Right-click a box** for its menu. **Open in table view** opens the table. **Add step** adds a
  step after the table's selected step (at the end if none is selected). **New table starting from
  this one** adds a table next to the box that starts from it. **Group** adds the table to a group
  or a **New group…**, and **Remove from group** takes it out. **Turn table off** and **Delete…**
  work as in the Tables panel ([chapter 3](#the-tables-panel)).
- **Right-click one of several selected boxes**: the menu starts with **Group these 3 tables…** and
  **Turn these 3 tables off** (or on), and **Group** and **Delete…** take all of them.

Right-click the empty background for **New table here**: the table appears where you clicked, in
the group whose frame you clicked in. The same menu has **Group the 3 selected tables…** when
tables are selected, **Collapse all groups** when a group is open, **Expand all groups** when a
group is collapsed, **Arrange automatically** and **Show all**.

![The right-click menu of a table on the map](guide/map-box-menu.png)

### Group tables

Groups make a big project easier to read, for example *Sources* for the imports, *Reports* for the
exports and *Checks* for tables that look for problems. A group is a colored frame on the map and
a folder in the table list.

1. Select the tables: Ctrl+click them, or Shift+drag a rectangle around them.
2. Press Ctrl+G, or click **+ Group** above the map.
3. Type a name, for example `Checks`, and click **OK**.

The status bar says which key jumps to the new group, for example "Group “Checks” created: press 3
on the map to jump to it".

The **group bar** above the map has a chip per group, for example `1  Sources (3)`. Click a chip, or
press its number (1 to 9), to jump to the group; 0 shows everything again. The keys work anywhere on
the map, but not while you type in a field. A chip that shows `✗ 2` has two tables with errors.
When not all chips fit, the arrows ◀ and ▶ beside them show the others.

Right-click a chip, or a frame's title, to **Jump to group**, collapse the group, select its
tables, add the selected tables to it, rename it, change its **Color**, **Turn all its tables
off**, or **Ungroup (the tables stay)**. Drag a box into a frame to add it to the group, or out
of the frame to take it out; drag a frame by its title to move the whole group.

The pictures of this section and the next show a bigger version of the demo: seven tables in the
groups *Sources*, *Reports* and *Checks*.

![Groups on the map: Sources, Reports and Checks, with a chip for each in the group bar](guide/map-groups.png)

### Collapse groups

Click ▾ at the right of a frame's title, and the group becomes one compact box. It lists only the
tables that are connected to tables outside the group (the arrows end there) and counts the
others (`⋯ 1 more table`). Its header sums up the status: **all ok**, **2 errors**, **all off**.
A line at the bottom counts the imports and the exports and commands of its tables, for example
`3 in · 2 out`. **Collapse all** in the group bar does this for every group: an overview of a big
project.

Double-click the header of a collapsed box (or click **Expand all**) to see the tables again.
Click a row to select that table; double-click it to open the table. Collapsed groups are saved
with the project.

![Collapse all: each group as one box, for an overview of a big project](guide/map-collapsed.png)

### What a table uses and what uses it

Click a box and press H, or click **Uses / used by** above the map, or right-click the box and
choose **Show what it uses and what uses it**. The tables it uses, directly or through other
tables, get a teal border, the tables that use it a violet one, and the arrows between them the
same colors. The other tables and arrows are dimmed. The status bar says, for example,
"“Orders with customers” uses 2 tables and is used by 1 · H or Esc ends the highlight".

The highlight follows the selection: click another box to see what that table uses. H again,
Esc or the button ends it. Steps that are turned off don't count, as in the calculation: turn a
step off, and its arrow leaves the highlight at once. In a collapsed group, a bar in the same
colors marks the rows of the highlighted tables; on the row `⋯ 2 more tables`, the bar is for
highlighted tables that the box doesn't list (its tooltip names them). Tables that the selected
table uses and that use it too, a circular reference, get a red border, and the status bar says
"… a circular reference with 2 of them".

![The highlight: Customers and Orders are used by Orders with customers, Revenue by customer uses it; the other tables are dimmed](guide/map-highlight.png)

### Find a table on the map

Press Ctrl+F anywhere on the map and type a part of a name. Matching tables get an orange
border; Enter jumps to the next one ("Table 1 of 3 containing “order” · Enter: next one"), and
opens a collapsed group if the table is in it. Esc clears the search and the selection and
takes you back to the map (so does **✕** at the end of the field, for the search). To find steps,
files, SQL or formulas instead, use the [Find panel](#the-find-panel) (Ctrl+Shift+F).

Other keys on the map: F2 renames the selected table, Del deletes the selected tables (after
asking) or the step of the selected arrow. Ctrl+Z undoes all of it.

## 7. Parameters

A parameter is a value the whole project uses, such as the day or month a report is for. You
define it once and write `{Name}` where a step needs it: in a file name, a filter, a formula or a
SQL query. For another month you change one value, or give it on the command line.

The example is a monthly report. Its table **Orders of the month** imports `orders.csv`, renames
its columns as in [chapter 2](#rename-the-columns), keeps the orders of one month that are not
cancelled, marks the large ones and exports them to an Excel file named after the month. Its
steps:

1. **Import CSV / text files**: `data/orders.csv`.
2. **Rename columns**: Bestellnr → `OrderNo`, Kundennr → `CustomerNo`, Datum → `Date`, Netto →
    `Net`.
3. **Filter rows by formula**: the orders of the month that are not cancelled (see
    [Use a parameter in a setting](#use-a-parameter-in-a-setting)).
4. **Calculate columns**: `Size` = `IIF([Net] >= {Limit}, 'large', 'normal')`.
5. **Export to Excel file**: `output/orders {Month}.xlsx`, sheet `{Month}`.

### Define parameters

1. Click **Parameters** in the toolbar, or choose **Project → Parameters…**.
2. Click **+ Add** and type a **Name**, for example `Day`.
3. Double-click the cell in **Value (fixed, or =formula)** and type the value, for example
    `2026-03-31`.
4. **Value now** shows the value and its type, "2026-03-31 (date)", or what is wrong.
5. Click **OK**. The tables are calculated again with the new values.

The example has three parameters: `Day` = `2026-03-31`, `Month` = `=STRFTIME({Day}, '%Y-%m')`
(gives `2026-03`) and `Limit` = `1000`. (`Day` is fixed because the example data ends in September
2026; a daily report uses a formula, see below.)

A name has letters A–Z, digits, `_` and spaces, and starts with a letter or `_`. Upper and lower
case don't matter where you use it.

![The Parameters dialog: Day, Month (a formula that uses Day) and Limit, with their values now](guide/parameters-dialog.png)

### Fixed values and formulas

A fixed value gets its type from how it is written:

| You type | Type |
|---|---|
| `2026-03-31` | date |
| `2026-03-31 08:30` | date-time |
| `1000`, `-5` | whole number |
| `2.50` | number |
| `D:\Reports` | text |

Write dates as year-month-day and numbers with a decimal point: `31.03.2026` and `1.000,50` are
texts.

A number with more than 15 significant digits, such as the ID `12345678901234567.25`, keeps all its
digits in formulas, SQL and texts. A date-time with an offset, such as `2026-10-01 08:30+02:00`, is
that moment in the local time of this PC, as `NOW()` is. A date-time parameter keeps at most 6
digits after the seconds. A value outside the ranges that Tafl takes in gives the parameter an
error, which **Value now** shows, and a step that uses it stops: a date-time with more digits after
the seconds, a date or date-time from a formula outside the years 1 to 9999, a fixed date-time with
an offset whose local time is outside them, and a number beyond the decimal numbers (`1.0e400`) or
with more than 1,000 digits before or after the decimal point
([chapter 15](#15-tafls-ranges-and-known-limits)). A fixed value such as `10000-01-01` is no date
but a text, as `31.03.2026` is.

A value that starts with `=` is a formula ([chapter 5](#5-formulas)), without columns: it can use
the parameters above it as `{Day}`. **↑** and **↓** change the order.

| Value | Gives |
|---|---|
| `=TODAY() - 1` | yesterday |
| `=STRFTIME({Day}, '%Y-%m')` | the month of `Day` as text: `2026-03` |
| `=LAST_DAY({Day})` | the last day of that month |
| `=STRFTIME(NOW(), '%Y-%m-%d %H-%M')` | date and time as text, for a file name |

Formulas are worked out when the project opens (in protected view: when you trust the project),
when you click **OK** in the dialog, on **Reload data** (Ctrl+R) and at the start of every run. In between, the values stay as they are, so
`=NOW()` doesn't change with every edit. A formula may take 5 seconds at most.

### Use a parameter in a setting

Write `{Name}` in settings you type: file names, folders, texts, column names, formulas and SQL,
also in connection settings. Numbers (such as **Skip lines at the top**), choices and checkboxes
take no parameters.

**File names, folders and texts** get the value as text. The example's export writes to **File**
`output/orders {Month}.xlsx`, **Sheet name** `{Month}`: the run writes `orders 2026-03.xlsx` with
the sheet `2026-03`. The step list keeps showing `{Month}`; the run's message has the real name.
Windows file names can't contain `:`, so take a time without colons, as `=STRFTIME(NOW(),
'%Y-%m-%d %H-%M')` above. A value in **Filter rows** works too: Date **is greater than or equal
to** `{Day}`. A date-time parameter alone in such a value, such as `{Now}` with the formula
`=NOW()`, is that moment of this PC's clock, as in formulas, also in a column with a time zone; so
it is in **Fill empty values** and in **Replace** (*Whole cell value*). A parameter inside other
text, such as `{Day} 08:30`, is read like a typed value.

![A parameter in a file name: output/orders {Month}.xlsx](guide/parameter-in-file-name.png)

**Formulas** get the value with its type: `[Date] = {Day}` compares dates, `[Net] >= {Limit}`
numbers. The example filters with **Filter rows by formula**:

```
STRFTIME([Date], '%Y-%m') = {Month} AND [Status] <> 'storniert'
```

Inside quotes and brackets the value is text: `'Report {Month}'` gives `Report 2026-03`, and
`[Net {Month}]` is the column "Net 2026-03". Typing `{` in a formula lists the parameters with their
values, and the line under the formula uses them: here "→ true for 17, false for 183 of all 200
rows".

![A parameter in a formula: {Month} is the month the report is for](guide/parameter-in-formula.png)

**SQL** gets the value written for the database: on SQL Server, `WHERE OrderDate = {Day}` becomes
`WHERE OrderDate = CAST('2026-03-31' AS date)`, and a text gets its quotes. A parameter can't
stand for a table or column name in SQL. The README has the details for SQL Server, for example for
`EXEC` ([Parameters](../README.md#parameters)).

In formulas and SQL (outside quotes and brackets), `{Name}` stands for a whole value: don't
attach it to other letters. `Sales_{Limit}` gives `Sales_ 1000`, not a name `Sales_1000`. In file
names and texts the value is pasted into the text: `sales_{Month}.xlsx` gives
`sales_2026-03.xlsx`.

### A report for yesterday

For a report that runs every morning for the day before, set `Day` to `=TODAY() - 1` and `Month`
to `=STRFTIME({Day}, '%Y-%m')`. On 1 April, `Day` is 31 March, so the first run of a month still
makes the report of the month before.

### Other values for one run

Give other values on the command line with `--set`; the project file stays as it is:

```
tafl.exe run monthly.tafl --set Day=2026-02-28
tafl.exe run monthly.tafl --set "Day==TODAY() - 7" --set Limit=2000
```

`Day==TODAY() - 7` sets `Day` to the formula `=TODAY() - 7`. Formulas below use the new value:
with `Day=2026-02-28`, `Month` is `2026-02`. The run first lists the values it used
(`{Day} = 2026-02-28` …). A name that is no parameter stops it ("Error: The project has no
parameter 'Foo' (its parameters: Day, Month, Limit)"). In a batch file, write `%` as `%%`
([chapter 12](#12-running-projects-on-a-schedule)).

### Rename a parameter, and mistakes

Renaming a parameter in the dialog renames it everywhere: in the steps, the connections and the
other parameters. Deleting one leaves `{Name}` in the settings, which then shows one of these
messages:

| Message | What to do |
|---|---|
| "There is no parameter {Dy} (Project → Parameters lists them)": a formula fails | Correct the name, or add the parameter. |
| "{Mnth} is not a parameter of the project: it was left as it is": a warning in other settings | The same. |
| "The parameter {Month} has an error: …": a step that uses it fails | **Value now** in the dialog shows the error. |
| "Error: column [Day] not found" in **Value now** | In a parameter's formula, write `{Day}`, not `[Day]`. |

Other braces stay as they are: `\d{4}` in a pattern is no parameter.

## 8. Databases

Tafl works with Microsoft SQL Server and SQLite:

- **Import from database** starts a table with a database table, a view or a SQL query.
- **Export to database** writes a table into a database table.
- **Run SQL command** runs SQL when the project runs.

All three use a **connection**, which says where the database is. Connections are saved with the
project. The example uses a SQLite file, `data/shop.sqlite`, with the tables `customers` and
`load_log`. It is not in the download, but Tafl can make it: see
[Make the example database](#make-the-example-database).

### Define a connection

1. Click **Connections** in the toolbar, or choose **Project → Connections…** (or **Edit…** next to
    a step's **Connection**).
2. Click **+ Add** and choose **Microsoft SQL Server** or **SQLite**.
3. Give it a **Name**, for example `Shop`: the steps use this name.
4. Fill in the settings (below) and click **Test connection**. Below the button you see
    "Connected — 2 tables and views", or what went wrong (you can copy the message).
5. Click **OK**.

Renaming a connection renames it in the steps too.

![Connections: a SQLite database file, tested](guide/connections-sqlite.png)

**SQLite**: **Database file** is the file, for example `data/shop.sqlite` (**…** to pick it). If the
file doesn't exist yet, imports and the test say "SQLite file not found: …"; an export creates it.

**SQL Server**:

- **Server**: for example `.\SQLEXPRESS` (SQL Server Express on this PC) or `SERVER01\SALES`.
- **Database**: for example `Sales`.
- **ODBC driver**: leave it empty, and Tafl takes "ODBC Driver 18 for SQL Server" or 17. Without
  one, the test says what to install. Windows' own driver "SQL Server" is used only if you enter it
  here; it reads dates as text.
- **Trust the server certificate**: on by default.

Tafl signs in with your Windows account: no password is entered or stored, and you can read and
change what your account may. A scheduled run uses the account of the task. A failed test shows
the message of SQL Server's driver, often in the language of Windows.

![Connections: a SQL Server connection with server and database; it signs in with your Windows account](guide/connections-sqlserver.png)

### Make the example database

To follow the examples of this chapter, let Tafl make `data/shop.sqlite`. Save a project in a
folder that has `customers.xlsx` in its subfolder `data`, as in
[chapter 2](#2-your-first-project-step-by-step).

1. Add the connection `Shop`: **SQLite**, **Database file** `data/shop.sqlite` (type it: the file
    doesn't exist yet).
2. Make a table that imports `customers.xlsx` as in
    [Bring in the customer names](#bring-in-the-customer-names): **Row with the column names**
    `3`, **Rename columns** (Kundennr → `CustomerNo`, Ort → `City`) and **Clean text** on Name
    with **Replace repeated spaces with one**.
3. Add **Export → Export to database**: **Connection** `Shop`, **Table** `customers`, **What to
    do**: **Replace all rows (delete them all, then add)**.
4. Add **Export → Run SQL command**: **Connection** `Shop`, **SQL**
    `CREATE TABLE IF NOT EXISTS load_log (Loaded TEXT, Rows INTEGER)`.
5. Run this table (Shift+F5).

The export creates the file and the table `customers` with the 6 customers ("Created table
customers", "customers: added 6 rows"), and the command adds the empty table `load_log`. Now
**Test connection** says "Connected — 2 tables and views".

### Read a table or a query

**+ New table → Import from database**:

- **Connection**, for example `Shop`.
- **Read**: **A table or view** (its name in **Table**, e.g. `customers` or `dbo.Orders`), or **A
  SQL query** in the database's own SQL (T-SQL for SQL Server). Ctrl+Enter applies the query.
- **Detect numbers and dates in text columns**: for databases that keep dates and numbers as
  text, as SQLite can. **Decimal separator**: *Detect automatically* (for a new step) reads
  numbers as the CSV import does: a column whose values show a decimal comma (`123,40`) has one,
  and amounts (`1.234,50 €`) and percentages (`12,5%`) become numbers; the step says which
  columns have a decimal comma. *Point* or *Comma*: only numbers and dates, with that separator;
  a decimal that a decimal number would round, such as `12345678901234.5678`, keeps its column
  text, with a warning. A step from a project of an earlier version has *Point*, which reads as
  that version did, except for such decimals. Date-times keep their nanoseconds
  (`08:30:00.000000001`) when they are between 1677 and 2262.

The example's table **Customers** reads 5 of the 6 customers:

```sql
SELECT CustomerNo, Name, City
FROM customers
WHERE City <> 'Wien'
```

Filter big tables in the query: only the rows you need are read. Numbers keep all their digits.
SQL Server `datetimeoffset` columns become date-times in UTC (08:30 +02:00 is 06:30 UTC), or
text with their offset (`2026-10-01T08:30:00+02:00`) when you choose *Text with the offset* in
**SQL Server datetimeoffset columns**. Steps saved before version 0.6.5 read text. SQL
Server's driver reads date-times to the microsecond: for a column with 7 digits of a second
(`datetime2(7)`, `time(7)`, `datetimeoffset(7)`) whose values have parts of a second, the step
warns that a 7th digit, if any, is cut; **Export to database** still finds such rows by key. A
`real` column gives the numbers its values show: 0.1, not 0.10000000149011612.

**Values outside Tafl's ranges**: a date or date-time outside the years 1 to 9999, or an exact
decimal of more than 38 digits, stops the step with a message that names the column. With *Cut them
to the limit, with a warning*, such dates become 0001-01-01 or 9999-12-31 (23:59:59.999999), and
such decimals are rounded to fit into 38 digits; the step warns in each run
([Values outside the ranges](#values-outside-the-ranges)).

Imports run while you edit, so they must change nothing. A SQLite file is opened for reading only:
a query that changes data stops with a message, and so do `ATTACH` and a PRAGMA that does more than
read. A database in WAL mode stays as it is, but SQLite can put its small `-shm` and `-wal` files
beside it to read it. On SQL Server, Tafl rolls back whatever a query changes, but a query that commits by itself
keeps its changes ([Projects from other people](#projects-from-other-people)).

A program that stops during a change leaves a SQLite file unfinished. An import only reads, so it
doesn't repair the file: it says so, and the file stays as it is. To repair the file, open it once
in its own program. If Tafl writes this file, for example when Tafl was ended during an export,
run a step that writes to it once: **Export to database** or **Run SQL command**.

![Import from database: a SQL query on the SQLite connection Shop](guide/db-import.png)

### Write into a database table

The step **Export → Export to database** runs only when you run the project, in one transaction:
if anything fails, the database stays as it was.

| What to do | What happens |
|---|---|
| **Add the rows** | adds all rows |
| **Replace all rows (delete them all, then add)** | the database table gets exactly these rows |
| **Replace the rows with the same key values (e.g. the same dates)** | e.g. key Month: the months in the data are deleted, then added |
| **Delete the rows where a condition is true, then add** | the condition in **Delete the rows where**, in the database's SQL, e.g. `[Date] = CAST(GETDATE() AS date)` |
| **Update the rows with the same key values** | changes the other columns, adds nothing |
| **Update the rows with the same key values, add the others** | updates, and adds the new keys |
| **Delete the rows with the same key values** | only deletes |

- **Connection** and **Table**: where the rows go, for example `Shop` and `revenue`. A table that
  doesn't exist yet is created by the first run (see below).
- **What to do**: see the table above.
- **Key columns** identify a row, for example OrderNo, or Date to replace whole days.
- **Create the table if it doesn't exist** (on by default) creates it with fitting column types.
- **Columns the database table doesn't have**: **Stop with an error**, or **Leave them out**.
- **Don't export an empty table**: nothing changes when the table has no rows. Turn it on with
  *Replace all rows*, which would otherwise empty the database table.

Columns are matched by name, without regard to upper and lower case. Time spans, lists and
records can't be stored: the export stops and names such a column, and so it does for whole
numbers beyond 9,223,372,036,854,775,807 in SQLite (change them to text first) and for a SQLite
table of more than 2,000 columns. A value that its column would change stops the export too, with a
message that names the column and a type that keeps it: on SQL Server, a value that a column
can't take, such as a whole number that a `float` or `real` column would round (2^53 + 1); in
SQLite, where the declared type of a column decides how it stores a value, a whole number beyond
2^53 in a `REAL` column, or a number of more digits than SQLite keeps in a column of numbers. A
decimal number in a SQLite column of text keeps its digits (`0.30000000000000004`, not `0.3`).

On SQL Server, a text for a date or time column is read as **Change type / format** reads it
without a format (`31.12.2025 08:30`, `2025-12-31`), or in a form of ISO 8601
(`2025-12-31T08:30:00`, `20251231`, with `Z` or an offset up to ±14:00 such as `+02:00`), the same
way in every mode. A `time` column takes the time of a date and time in either form. A time alone
(`08:30`) for a `datetime`, `smalldatetime` or `datetime2` column is on 1 January 1900, as SQL
Server stores it. For a `date` or `datetimeoffset` column, a time alone, in a text or as a time
value, stops the export: it has no date. A text whose meaning depends on the language, such as `12/31/2025` or
`08:30 PM`, or that Tafl can't read, stops the export and is named. Values with more digits of a
second than a `datetime2`, `time` or `datetimeoffset` column holds are cut, with one warning for
all such columns (`08:00:00.5` is `08:00:00` in a `time(0)` column); a text keeps up to 7 digits.
`datetime` and `smalldatetime` columns round values to their own steps (1/300 s, whole minutes),
as their types say, without a warning. Exact decimals go into a text column with all their
decimal places (`2.00`, as SQL Server's `CAST` writes them). Updating needs one row per key value,
as the table's column compares them: `abc` and `ABC` are one value in a case-insensitive column.

The example's table **Revenue by month** adds up the orders per month and exports them to the
table `revenue`, replacing the rows with the same Month. The first run says "Created table
revenue" and "revenue: added 9 rows"; every later run "revenue: deleted 9 rows, added 9 rows".
Months are replaced, never doubled. How values are stored (types, time zones, collations) is in
the README ([Exporting to a database](../README.md#exporting-to-a-database)).

![Export to database: replace the rows of the same months in the table revenue](guide/db-export-settings.png)

### Run SQL when the project runs

**Export → Run SQL command** runs any SQL when the project runs: a stored procedure after an
export (`EXEC dbo.RefreshReport`), a `DELETE` or an `UPDATE`. The table passes through unchanged.
The example's last step notes each load ("Done: 1 row changed"):

```sql
INSERT INTO load_log (Loaded, Rows)
SELECT datetime('now', 'localtime'), COUNT(*) FROM revenue
```

- It runs in one transaction. On SQLite, leave out `BEGIN` and `COMMIT`: the step refuses them.
  On SQL Server, the command's own `BEGIN TRAN … COMMIT` (also across `GO` batches) and a `CATCH`
  with `ROLLBACK` and `THROW` work as in SQL Server Management Studio. A `COMMIT` that ends the
  step's transaction, or a `BEGIN TRAN` without `COMMIT`, stops the step with a message that says
  what may already be stored; so does a procedure that does it. A `ROLLBACK` ends every open
  transaction, also the step's, even after a `BEGIN TRAN` of the command: it undoes what the
  command changed, and the step stops. To undo only a part of the command, use `SAVE TRAN name`
  and `ROLLBACK TRAN name`.
- After a `COMMIT` that ended the step's transaction, the step stops after that batch, also when
  the batch ends with `RETURN` or begins a transaction of its own, and the batches after it don't
  run. What came before the `COMMIT` is stored, and so is what the statements after it changed,
  except in a transaction that they began and didn't commit: that is undone. When a statement fails
  after such a `COMMIT`, the message says so too.
- On SQL Server, separate batches with `GO` lines as in SQL Server Management Studio; `GO 3`
  runs a batch three times.
- Put it after the export it belongs to. When a step fails, the steps after it don't run.

Before you run a project from someone else, look at its database exports and SQL commands
([Projects from other people](#projects-from-other-people)).

## 9. Excel and files

The settings of every import and export are listed in [chapter 4](#4-actions), the Excel import
with title rows, merged cells and formulas too. This chapter shows the formatted Excel export,
how to replace one sheet of a workbook, and how to read all files of a folder.

### Export a formatted Excel file

**Export → Export to Excel file** writes the table as an Excel table, with a bold and frozen
header row, filter buttons and fitting column widths (each can be turned off), and an optional
**Table style** with banded rows: *Light grey*, *Light blue*, *Medium blue*, *Medium green* or
*Medium orange*. The table is named after the sheet.

Formats use Excel's codes. **Date format**, **Date-time format**, **Whole number format** and
**Decimal number format** apply to all columns of a type (exact decimals without decimal places,
such as IDs from a database, get the **Whole number format**); **Formats for single columns** to
one column, for example Net as `#,##0.00 €` or a share as `0.0%`: one row for each column, as two
different formats for one column stop the step. An empty format, or one of only spaces, tabs,
line breaks, the control characters U+000B, U+000C and U+001C to U+001F, and Unicode format
characters (category Cf), such as U+200B and U+FEFF, is the default: `dd.mm.yyyy`,
`dd.mm.yyyy hh:mm:ss`, `0` and `#,##0.00`. A row of **Formats for single columns** with such a
format sets no format: its column gets the format of its type, or that of another row for it.
Any other format with a control character from U+0000 to U+001F other than a line feed, such as a
tab or a carriage return, or with U+FFFE, U+FFFF or a lone surrogate half, which an Excel file
can't hold, stops the step: "Date format: the format holds the character U+0001, which an Excel
file can't hold in a format. Remove it". Before you run the project, the step shows this as a
warning. A line feed, DEL and U+0080 to U+009F are written as they are. The cells keep real
numbers and dates, and Excel shows them with the separators of your Windows settings. The demo
exports its orders this way:

![Export to Excel file: file, sheet, what to do when the file exists, table style and formats](guide/excel-export-settings.png)

- **Close the file in Excel before you run the project.** Otherwise the export stops with
  "orders.xlsx is open in another program (e.g. Excel): close it and run again".
- The new file replaces the old one only when it is complete: if an export fails, the old file
  stays as it was. A missing folder is created.
- A sheet holds 1,048,575 rows below its header: a bigger table stops the export (filter it, or
  export to CSV). Texts, lists, records and column names longer than 32,767 characters are cut,
  with a warning: "1 text was cut to 32,767 characters (an emoji counts as two), the most an Excel
  cell holds" ("1 column name was cut …: “…”" for a column name). As in Excel, an emoji or another
  character beyond U+FFFF counts as two, and the cut never splits such a character.
- Excel keeps 15 significant digits of a number: a longer whole number or exact decimal (an ID
  such as `9007199254740993`) is rounded there. It stays a number, and the step warns how many
  each column has. To keep all digits, change the column to text before the export
  (**Change type / format**).
- An Excel file holds dates and date-times from 1900-01-01 to 9999-12-31 23:59:59.999, and a
  workbook of the 1904 date system, whose sheet the export replaces, from 1904-01-01. A date-time
  after 9999-12-31 23:59:59.999 and before 10000-01-01, such as the end of SQL Server's `datetime2`,
  9999-12-31 23:59:59.9999999, is written as 23:59:59.999, the last moment that the file holds,
  without a warning. Other dates outside stop the export before it changes a file: "Excel files hold
  dates from 1900-01-01 to 9999-12-31 23:59:59.999 (earlier ones are shown as ##### or as another
  day). Dates outside: When has 1 (e.g. 1899-12-31). …". To export such values, change the column to
  text before the export (**Change type / format**).
- The file holds Excel's day numbers, in which 1 is 1900-01-01 (in a workbook of the 1904 date
  system, 0 is 1904-01-01). They were checked with LibreOffice, not with Excel. LibreOffice shows
  January and February 1900 one day earlier than these numbers mean, 1900-01-01 as 31.12.1899; from
  1900-03-01 on, it shows the same days. In LibreOffice, a date-time in the last half second of a
  day shows as 00:00:00 of the next day with a format to the second or to the minute, such as the
  default `dd.mm.yyyy hh:mm:ss`: 9999-12-31 23:59:59.999 shows as 01.01.10000 00:00:00. Other times
  show with the fraction cut (08:30:15.6 as 08:30:15). For such values, use a format with `.000`,
  such as `dd.mm.yyyy hh:mm:ss.000`.
- A sheet name has 1 to 31 characters, in which an emoji or another character beyond U+FFFF
  counts as two, as in Excel. Spaces at its start and end, also others such as U+00A0 and U+3000,
  don't count: they are cut ([Known limits](#known-limits)), so a name of only spaces stops the
  step. An empty **Sheet name** is `Sheet1`. A sheet name has none of `[ ] : * ? / \`, no control
  character (U+0000 to U+001F and U+007F to U+009F), such as a tab or a line break, also not at its
  start or end, and no U+FFFE, U+FFFF or lone surrogate half; it can't start or end with `'`.
- An Excel table can't tell `Name` from `NAME`: with two such column names, the export stops
  before it changes a file. Add a **Rename columns** step for one of them.
- Text stays text, exactly as it is, in the cells and in the column names, also when only one
  sheet is replaced: `=1+1` is text and no formula, `<r>bold</r>` is text and no rich text, and a
  web address is text and no clickable link, so a column of web addresses is not clickable in the
  file. Fitting column widths follow the texts as they are.

### Replace only one sheet

A report workbook often has a data sheet and other sheets with formulas, charts and pivot tables
built on it. With **If the file exists**: **Replace only this sheet, keep the other sheets**, the
export writes only its sheet; everything else in the workbook stays as it is.

The example is `examples\excel-check.tafl` in the Tafl folder. It opens in protected view: click
**Trust this project** once, as for [the demo](#open-the-demo). Its table *Data* keeps the orders
above 500 (161 rows) and exports them to the sheet *Data* of `output/excel-check.xlsx`.

1. Run the export once. When the file doesn't exist yet, it is created with this one sheet.
2. In Excel, build the report on other sheets. Use the Excel table in formulas, for example
    `=SUM(Data[Net])`, and as the source of pivot tables: it always has all the rows. Save and close.
3. Every run now replaces only the sheet *Data* ("Wrote 161 rows to sheet 'Data' of … (sheet
    replaced, the other sheets are kept)").

- The sheet keeps its name, place and tab color, and its Excel table keeps its name. A sheet that
  doesn't exist yet is added as the last one.
- Charts, named ranges and pivot tables over the old rows are set to the new rows. Fixed ranges
  in formulas, such as `=SUM(Data!C2:C500)`, stay as they are: use the table or whole columns.
- Excel recalculates the formulas and refreshes the pivot tables when it opens the file.
- What the replaced sheet itself holds goes with it, for example its own charts and comments (the
  step warns). A sheet with its own pivot tables or slicers isn't replaced at all: move them to
  another sheet.
- A `.xlsm` workbook with macros works too, as long as it exists.

This was checked with LibreOffice, not with Excel: check your report in Excel before you rely on it.
[A ten-minute check in Excel](excel-check.md) lists what to look at.

![Export to Excel file with Replace only this sheet, keep the other sheets](guide/replace-sheet-settings.png)

### All files of a folder

The CSV, Excel and Parquet imports can read all files of a folder, and of its subfolders, into
one table. The example folder `exports` has a file per month, `2026\01\orders_2026-01.csv` to
`2026\09\orders_2026-09.csv`:

1. **+ New table → Import CSV / text files**.
2. **Read**: **All files in a folder**; **Folder**: `exports`.
3. **File names**: `orders_*.csv` (`*` stands for any text; several patterns with `;`).
4. Tick **Include subfolders (all levels)** and **Add a column with the path below the folder**.

The table has the rows of all files; in the picture, the 200 orders of the nine files. The
columns **File** and **Path** come first and say where each row came from.

To try it yourself, make the folders `exports\2026\01` and `exports\2026\02` next to your project
file, and copy `examples\data\orders.csv` into them as `orders_2026-01.csv` and
`orders_2026-02.csv`. The table then has 400 rows, 200 from each file.

![All files of a folder and its subfolders in one table, with the columns File and Path](guide/folder-import.png)

- Files are read in name order, with numbers in natural order (`day2` before `day10`). Names
  starting with `~$` are left out: Excel's lock files and files an export is still writing.
- Each CSV file is read with its own delimiter, encoding, decimal separator and date format:
  `1,50` in one file and `1.50` in another are both 1.5, and `31.01.2026` in one file and
  `2026-02-01` in another are both dates. Run results name the decimal separator of each file
  when they differ. A column with only blanks in a file is empty there.
- Columns are matched by name; a column a file doesn't have stays empty in its rows. A column
  with different types in the files gets a type that holds every value, as in **Append**, or
  becomes text with a warning, for example "“Nr” is text: it has different types in the files
  (date, integer)". The same holds for several sheets of a workbook ("… in the sheets"). Of CSV
  files, such a column has the text of the files (`31.01.2026`), and a column that is text in one
  file (`n/a`) stays text without a warning, as in one file.
- New, changed or deleted files are noticed: the table is read again.
- For Excel files, the column **Sheet** names the sheet when several are read.

Calculated columns take more from **Path** and **File**:

| Formula | Gives |
|---|---|
| `SPLIT_PART([Path], '\', 1)` | the year folder, `2026` |
| `SPLIT_PART([Path], '\', 2)` | the month folder, `01` |
| `TRY_CAST(REGEXP_EXTRACT([File], '\d{4}-\d{2}-\d{2}') AS DATE)` | the date in a name like `orders_2026-02-17.csv` |

A folder without matching files stops the import with "No files named orders_*.csv in …". For a
folder that is empty on some days, choose what happens in **When there are no files**
([chapter 11](#11-days-without-data-and-a-daily-inbox)).

To list the files of a folder without reading them, for example to check what arrived, start a table
with **Files in a folder** ([chapter 4](#imports-the-first-step-of-a-table)).

## 10. Data sheets

Some data is not in a file: a list in a mail, a table on a web page, some lines from an ERP system. A data sheet
brings it into a project: copy the data with Ctrl+C, paste it into a sheet, and add the sheet as a
table.

The sheet is only the way in. **Add as table** writes the data into a file of yours, and a normal
table with one import step reads that file. The table then works like every other: on the map,
in groups, merges, runs and the Find panel. The data stays in that file: none of it goes into
the project file.

### Paste data into a sheet

The example is a list of budgets that came in a mail. To try it, open the demo (the first time,
click **Trust this project**), select these lines and press Ctrl+C:

```
CustomerNo;Name;Budget;Valid from
00017;Müller GmbH;12.500,00;01.03.2026
00023;Schröder & Söhne;8.250,50;01.03.2026
00105;Nord Logistik;1.200,00;15.04.2026
```

Then click **+ New table** and choose **Paste from clipboard**. On the map, **+ New table** has the
same entry, and a right-click on an empty spot has it under **New table here**: the table then
goes to that spot, or into the group there.

A sheet opens in a window of its own, with the data in it. It doesn't block the main window, so
you can keep the map in view beside it.

![A data sheet with the list of budgets: First row has the column names is on, and the line at the bottom says how the text was split](guide/sheet-pasted.png)

- **First row has the column names** is on when the sheet has at least 2 rows and 2 columns and the
  first row has no empty cell and no cell that is only a number or a date. Click it to change that:
  off, the first row is data, and the columns are named *Column 1*, *Column 2*, … Nothing moves, so
  you can try it.
- The line at the bottom says the size of the sheet and how the text was split: "Pasted 3 rows × 4
  columns, split at semicolons".

Tafl reads only the plain text of the clipboard, which is the same for every program:

- Text with tabs is split at the tabs. Spreadsheet programs write this, on every line. A tab on
  only some lines gives way to semicolons, commas or `|` when those make a bigger table.
- Other text is split at the semicolons, commas or `|` that make the biggest table. A comma in a
  number (`1,50`) or in a sentence (`Hallo Hans,`) doesn't count for that.
- A title, a greeting or a closing line around the table stays in the first column: delete its
  row, then click **First row has the column names**. So does a line between two tables: both
  tables land in one sheet.
- Text without a table, such as one row, goes by its first line: the separator that splits it
  most. A separator at the end of the line doesn't count.
- A list in a frame of `|`, as in a list from an ERP system or a Markdown table, loses the `|` at the start and
  the end of each line and its ruler lines (`-----`). The cells keep their spaces.
- Cells in quotes with line breaks in them, as spreadsheet programs write them, stay one cell. A
  line break shows as `↵`.
- Rows at the end and columns at the right without a value are left out.
- One column of values is fine, also with decimal commas, units or other texts among them: `1,50`,
  `1.234,50 €`, `12,5 %`, `12,-`, `1,234.50`, `$1,234,567` and `n/a` are not split at the comma.

A list such as `Müller, Hans` has no other separator, so it is split at its commas. So is a list
of forms that Tafl doesn't read as numbers: `EUR12,00`, `1,5-2,5`, `100,200,300`. Then **Paste
as one column**, at the bottom of the window, takes the lines as they are. It is there after a split at semicolons, commas or `|`,
after a list in a frame and after tabs on only some lines, until the next change. Undo then takes
back the whole paste: paste again for the split table.

**Empty sheet**, the next entry of the menu, opens a sheet with 3 columns and 20 rows to type into.

### Change the sheet

| To do this | Do this |
|---|---|
| Change a cell | Type: the text replaces the cell. F2 or a double-click keeps the text. Enter applies and goes down, Tab goes right, Esc cancels. |
| Put a line break into a cell | Shift+Enter while you edit the cell. |
| Paste more data | **Paste** (Ctrl+V) pastes at the selected cell, and the sheet grows when needed. In an empty sheet whose columns still have their automatic names, Paste at the first cell replaces the sheet, and the first row can become the column names. After you name a column, Paste puts the data into the cells as they are: your names stay, the first pasted row stays data, and the sheet keeps its rows. **Paste below** pastes below the last row with a value. |
| Write one value into many cells | Select the cells, then **Fill…**. Or edit one of them and press Ctrl+Enter. **Paste** of one value does the same. |
| Copy cells down or to the right | Ctrl+D copies the top row of the selection into the rows below it, Ctrl+R the left column into the columns on its right. With one row or column selected, the one above or on the left is copied. |
| Clear cells | Del. Right-click a cell for **Copy**, **Paste**, **Fill…** and **Clear** too. |
| Add rows and columns | **+ Row** adds a row below the selected cell, **+ Column** a column to its right. Right-click a cell or a row header for **Insert row above** and **Insert row below**, a column header for **Insert column left** and **Insert column right**. Enter in the last row adds a row, and so does Tab at its end. |
| Delete rows and columns | **Delete rows** and **Delete columns** delete those of the selected cells. |
| Rename a column | Double-click its name, or right-click it and choose **Rename…**. With **First row has the column names** on, this changes the first row. |
| Take back a change | **Undo** (Ctrl+Z) and **Redo** (Ctrl+Y or Ctrl+Shift+Z), up to 100 changes back. A sheet has an undo of its own: the undo of the project doesn't touch it. |

Ctrl+C copies the selected cells as the data panel does it, for pasting into Excel or into another
sheet. All keys are in [Keyboard shortcuts](#keyboard-shortcuts).

### Add as table

1. Click **Add as table…** (Ctrl+S).
2. Enter the **File name**, here `budgets`, and choose the **Format** and the **Folder**.

    ![Add as table: the file name budgets, the format Excel workbook (.xlsx), and the folder](guide/sheet-add-dialog.png)

3. Click **Add as table**.

Tafl writes the file, adds a table named after it, and closes the sheet. The status bar says where
the data is. The table has one import step, and every column is text.

![The new table budgets: one step, Import Excel files, every column text, and the button Edit in sheet in the step's settings](guide/sheet-table.png)

| Format | What Tafl writes | The step that reads it |
|---|---|---|
| **Excel workbook (.xlsx)**, the default | one sheet, `Sheet1`, every cell as text | **Import Excel files** |
| **CSV file (.csv)** | UTF-8, with semicolons | **Import CSV / text files**, with **Detect numbers and dates** off |
| **Text file with tabs (.txt)** | UTF-8, with tabs | the same |
| **Parquet file (.parquet)** | every column as text | **Import Parquet files** |

Every format gives back exactly what the sheet shows. Only what is spare stays out of the file:
rows at the end without a value, and columns at the right with no value and no name of their own.
An Excel file holds at most 1,048,575 rows below the column names and 32,767 characters in a
cell (an emoji counts as two): for more, the dialog asks for another format. It also takes long:
1,000,000 rows of 20 columns take about 2 minutes to write and about 2.6 GB of memory to read, and
the dialog says so. CSV and Parquet take seconds.

- **Folder**: the folder of the project. A project that is not saved yet starts in the folder of
  the last project, keeps the file's full path, and says so. A file in the project's folder, or
  below it, is stored relative to the project, as in
  [Start a project](#start-a-project).
- A file of that name that exists already: Tafl asks. **Replace it** overwrites the file, and the
  tables that read it get the new data.
- A file name can't contain `{`, `}` or `%` and can't start with `~`, as they have a meaning in the
  settings of a step, and it has no `/` or `\`: the **Folder** says where the file goes. A folder
  with a `%NAME%` that Windows knows, or with the `{Name}` of a parameter, can't be used either:
  choose another one.
- The old file stays until the new one is complete, and **Stop**, while the file is written, leaves
  it as it was. For a big `.xlsx` file, the last part of the writing takes some seconds: Stop waits
  for it. When something goes wrong, for example the file is open in another program, Tafl
  says so, and the sheet stays open with its data.
- **Undo** in the main window takes the table away, and the file stays. The file also stays when
  you delete the table: Tafl doesn't delete it.

### Text stays text

Every column of a sheet is text, exactly as pasted: `00123`, `1,50`, `27.02.2026` and `1E5` stay
as they are. Tafl doesn't guess, so no leading zero gets lost, and no value turns into something
else without notice.

The plain text of the clipboard has no types. A date or a number arrives as the characters that
the other program shows: a cell that holds 1,4999 and shows `1,50` arrives as `1,50`. A cell that
shows `####`, because its column is too narrow, may arrive as `####`: make the column wider before
you copy.

To turn a column into numbers or dates, add a **Change type / format** step after the import:

1. Select the table *budgets* and click **+ Add step → Columns → Change type / format**.
2. In **Columns**, fill in one row for each column:

    | Column | New type | Format | Text in the sheet | Result |
    |---|---|---|---|---|
    | Budget | Decimal number | (empty) | `12.500,00` | 12500 |
    | Valid from | Date | `dd.mm.yyyy` | `01.03.2026` | 1 March 2026 |

3. **Decimal separator in text**: *Comma: 1.234,56* for numbers like these, *Point: 1,234.56* for
    numbers like `12,500.00`.

The grid now shows *number* and *date* under the names of the two columns. CustomerNo stays text,
with its leading zeros, so it still matches the customer numbers of the demo's orders in a merge.

![Change type / format after the import: Budget is a decimal number and Valid from a date, with the text comma as decimal separator](guide/sheet-change-type.png)

A value that can't be converted becomes empty, and a warning names it ("Budget: 1 value(s) could
not be converted to Decimal number, e.g. 'n/a' (now empty)"); **Values that can't be converted**
can make it an error instead. [Change type / format](#columns-names-order-types-pivot-and-unpivot)
has all formats. To correct the value itself, use **Edit in sheet**.

### Edit in sheet

Click the import step of the table: its settings have a button **Edit in sheet**. It opens the
source: the file as it is, which is the data at the first step of the table. The sheet never
shows the result of later steps, and they stay as they are.

![Edit in sheet: the budgets as text, with one budget changed, and the button Save](guide/sheet-edit.png)

Change what you need and click **Save** (Ctrl+S). Tafl writes the file back, again with the old
file kept until the new one is complete, and every table that reads the file is calculated again,
with the tables that use it. The window stays open. The project now has unsaved changes, as it
notes the state of the file.

This window differs from a new sheet in two ways: it has **Save** instead of **Add as table…**, and
no **First row has the column names**, because the first row of the file holds the names. Rename a
column as before; the later steps that name the old column then stop with their usual message.

- The button is there only for a file that a sheet wrote. Other files can have cell formats and
  formulas, which saving would lose. When you choose another file in the step, the button goes,
  and it comes back with **Undo**.
- **Undo** in the main window doesn't bring back the old file. **Undo** in the sheet does, with
  another **Save**, while the window is open.
- A second click on the button brings the open window to the front: one file has one window.
- When you open another project, the window stays open and says so: **Save** then writes only the
  file.

Tafl doesn't overwrite a change made outside Tafl without a question:

| When | Tafl says | What you can do |
|---|---|---|
| You click **Edit in sheet**, and the file is not as Tafl last wrote it | "“budgets.xlsx” has changed since Tafl wrote it." | **Open in sheet** shows its values as text. Saving then replaces the file with these values: formulas, cell formats and added sheets are lost. |
| You click **Edit in sheet**, and the file is gone | "“budgets.xlsx” is not there any more" | Put the file back, or choose another file in the step's settings. |
| You save, and the file has changed since the sheet read it | "“budgets.xlsx” has changed since it was opened in this sheet." | **Save anyway** replaces those changes. **Cancel** keeps the sheet open. |
| You save, and the file is gone | "“budgets.xlsx” was moved or removed since it was opened in this sheet." | **Save** writes it again. |
| You save, and the file is open in Excel | "budgets.xlsx is open in another program (e.g. Excel): close it and try again" | Close the file and click **Save** again. Nothing is lost. |

The first question comes once for each change of the file: after **Open in sheet**, the next click
opens the file without it. Tafl tells a change by the time and the size of the file, so a copy of
the file with a new time counts as a change as well. Then **Open in sheet** is safe.

### An unsaved sheet is a draft

Until you add a new sheet as a table, its data is only in that window: Tafl keeps no copy, and it
is gone if the app crashes. A `•` in the title bar marks a sheet with unsaved data.

A known limit: a small, unusual file can end the program. An unusual or damaged Excel or Parquet file
of a few kilobytes can make Tafl close at once while it reads the file, without a question. An unsaved sheet
is then lost. So add a sheet as a table before you open a file or a project that you don't know.

- Closing a sheet with unsaved data asks first: **Add as table…**, **Don't keep** or **Cancel**.
  After **Edit in sheet**, it asks **Save**, **Don't save** or **Cancel**.
- Closing Tafl asks this for each such sheet, then about the project.
- Opening another project leaves the sheets open: **Add as table** adds to the project that is open
  then.

### What a sheet is not

A sheet is no spreadsheet program. It has no formulas, no cell formats and no calculations: `=A1+B1`
is a text like any other. Filters, calculations and formats are steps of the table
([chapter 4](#4-actions)), so that they work on the new data as well when the file changes.

A sheet holds at most 40,000,000 cells and 16,384 columns. For data that a program writes again and
again, a sheet is the wrong tool: import its file, so that every run reads the new data.

## 11. Days without data and a daily inbox

Many jobs work on files that another program drops into a folder every day. Some days nothing
arrives, and some files have no rows. This chapter builds such a project and shows the three
options for those days.

### The daily inbox example

A program writes each day's orders into a folder `inbox`: `orders_2026-02-17.csv`,
`orders_2026-02-20.csv` and so on, with the columns of `orders.csv` from
[chapter 2](#2-your-first-project-step-by-step). The project reads all files in `inbox`, leaves
out the cancelled orders, writes the rest to an Excel file, and moves the files it read into a
folder `archive`, so that the next run doesn't read them again. A second table, *Large orders*,
writes the orders of 2,000 or more to a CSV file.

The project is `C:\Reports\daily-inbox\inbox.tafl`, with the folders `inbox` and `archive` next
to it. In the pictures, `inbox` holds three days with orders and one file with only its header
row: 11 orders, 8 after the filter, 4 of them large. To try it yourself, copy
`examples\data\orders.csv` into `inbox` under a name such as `orders_2026-02-17.csv`.

### Import the inbox

1. Start a new project (Ctrl+N) and save it as `inbox.tafl` in `C:\Reports\daily-inbox`
    (**File → Save as**), so that the folders are stored relative to it.
2. **+ New table** → **Import CSV / text files**, **Read**: **All files in a folder**.
3. **Folder**: `inbox`. The table takes the folder's name: rename it to `Daily orders` (F2).
4. **File names**: `orders_*.csv` (`*` stands for any text).
5. **When there are no files**: **Skip the rest of the table**.
6. Add **Rename columns** (Bestellnr → `OrderNo`, Kundennr → `CustomerNo`, Datum → `Date`,
    Netto → `Net`) and **Filter rows** (Status **does not equal** `storniert`), as in
    [chapter 2](#2-your-first-project-step-by-step).

All files become one table, read in name order. The first column, *File*, says which file a row
came from (**Add a column with the file name** is on by default).

![The daily inbox: all orders_*.csv files of the folder inbox, and what to do when there are none](guide/inbox-import.png)

**When there are no files** decides what happens on a day when no file matches:

| Choice | On a day without files |
|---|---|
| **Stop with an error** (the default) | The import fails with "No files named orders_*.csv in …": the table is red, and a run fails. |
| **Continue with an empty table** | An empty table, with a warning. It has only the column *File* (and *Path*, if that column is switched on), so a later step that names another column fails, here *Rename columns* ("column 'Bestellnr' not found"). |
| **Skip the rest of the table** | An empty table, and the steps after the import are skipped, also the exports and file commands. This is not an error. |

A folder that doesn't exist is always an error ("Folder not found: …"), whatever you choose: a
misspelled folder never passes for a quiet day.

### Export, then move the files

1. **+ Add step** → **Export** → **Export to Excel file**: **File** `output/daily orders.xlsx`,
    **Sheet name** `Orders`, and switch on **Don't export an empty table**.
2. **+ Add step** → **Files** → **Move files**: **Which files**: **All files this table's import
    read**; **To folder**: `archive`; **If a file of that name is there already**: **Keep both:
    name (2).csv** (the default: a file that comes a second time is kept as
    `orders_2026-02-21 (2).csv`).

**All files this table's import read** takes every file the import read, also a file with only a
header row or one whose rows the filter removed. Otherwise such a file would stay in `inbox` and
be read again every day. Keep the move in the table that imports the files: other tables don't
know which files the import read.

The move comes after the export. If the export fails, for example because the Excel file is open,
the move doesn't run, and the files stay in `inbox` for the next run. A file that arrives during
the run stays there too. While you edit, the move says **on run**, like the exports: it runs only
when you run the project.

![Move files: every file the import read goes to the folder archive](guide/inbox-move-settings.png)

Tips:

- To keep one Excel file per day instead of replacing it, put a parameter into the file name
  ([chapter 7](#7-parameters)): a parameter `Today` = `=TODAY()` and the file
  `output/daily orders {Today}.xlsx` give `daily orders 2026-10-21.xlsx`.
- If the import reads subfolders, switch on **Keep the subfolders of the paths** in the move:
  `2026\02\orders.csv` then goes to `archive\2026\02\orders.csv`.

### A second table for large orders

1. **+ New table** → **Start from another table**, **Table**: *Daily orders*. Rename the table to
    `Large orders`.
2. **+ Add step** → **Rows** → **Filter rows**: Net **is greater than or equal to** `2000`.
3. **+ Add step** → **Rows** → **Skip the rest if a table is empty** (see
    [A day without rows](#a-day-without-rows)).
4. **+ Add step** → **Export** → **Export to CSV / text file**: **File** `output/large orders.csv`.

Save the project (Ctrl+S).

### Run the inbox project

Press F5 (**Run project**). With the files of the pictures, *Daily orders* says in **Run
results** "Wrote 8 rows to C:\Reports\daily-inbox\output\daily orders.xlsx (sheet 'Orders')" and
"Moved 4 files to C:\Reports\daily-inbox\archive", and *Large orders* wrote 4 rows (with a copy
of `orders.csv`, the counts are bigger). `inbox` is empty now.

Right after the run, the window shows what a day without files looks like. The import of *Daily
orders* shows `0 × 1` (only the *File* column), and the steps after it are grey and say
**skipped**. The data panel and the step's settings say why: "skipped: no files named
orders_*.csv in C:\Reports\daily-inbox\inbox". The table's dot stays green: this is not an error.
*Large orders* skips its steps too, because the table it starts from has no data.

![A day without files: the steps after the import are skipped, and that is not an error](guide/inbox-day-without-files.png)

### A day without files

Press F5 again while `inbox` is empty. The run succeeds: "Run finished at …: 2 tables, no
errors". *Daily orders* shows "ok, rest skipped: no files named orders_*.csv in …". Its export and
its move didn't run, so `daily orders.xlsx` keeps the orders of the last day that had files.
*Large orders* shows "ok, rest skipped: the table “Daily orders” has no data (its rest was
skipped)": a table that starts from, merges or appends such a table skips its rest too.

![Run results on a day without files: the run succeeds, the exports and the move are skipped](guide/inbox-run-skipped.png)

On the command line, the skipped steps have a `–`, and the run ends with exit code 0, so a
scheduled run ([chapter 12](#12-running-projects-on-a-schedule)) doesn't report an error on a
quiet day.

### A day without rows

Sometimes files arrive, but the table has no rows: the files have only a header row, or the
filter leaves nothing. Two options help:

- **Don't export an empty table** (in every export, off by default): when the table has no rows,
  this export leaves the file or database table as it is, and the step says "Not exported: the
  table is empty". The steps after it still run, so the move still archives a header-only file.
  Without the option, the export writes a file with only the header row.
- **Skip the rest if a table is empty** (a step under **Rows**): when the table has no rows at this
  step, the steps after it are skipped. **Which table**: **This table (the data at this step)**, or
  **Another table**, for example to export a customer list only on days when *Daily orders* has
  rows.

An example: a file `orders_2026-02-21.csv` with one order below 2,000 arrives (in the picture,
an order of 962,71), and you press **Reload data** (Ctrl+R). In *Large orders*, the filter leaves
0 rows, step 3 says "The steps after this one are skipped: the table is empty.", and the export
is skipped. A run shows "ok, rest skipped: the table is empty".

To try it, copy `examples\data\orders.csv` into `inbox` as `orders_2026-02-21.csv`, open the copy
in Notepad, and delete all lines after the second: the header and an order of 82,03 are left.
Save it, then press Ctrl+R.

![Skip the rest if a table is empty: no large orders today, so the export is skipped](guide/skip-if-empty.png)

Where people go wrong:

- Don't put **Skip the rest if a table is empty** before the move in *Daily orders*: on a day with
  only a header-only file it would skip the move, and that file would be read again every day.
- A skipped export keeps its old file, which then shows the last day with data. If the people who
  use the file should see that nothing came today, leave **Don't export an empty table** off.

To move only the files that still have rows at the move, choose **Which files**: **Listed in a
column**, **Column with the files**: *File*, **Paths in the column are below**: `inbox`. The other
files stay in `inbox` for the next run.

### Which option to use

| Option | Where | What it leaves out | Use it for |
|---|---|---|---|
| **When there are no files**: **Skip the rest of the table** | Folder imports (CSV, Excel, Parquet) | The steps after the import, and the rest of the tables that use this table | A folder that is empty on some days |
| **Skip the rest if a table is empty** | A step under **Rows** | The steps after it, when this table (or another one) has no rows | A table that should export only when it has rows |
| **Don't export an empty table** | Every export | Only this export; the steps after it still run | An export in a table that moves or deletes its files afterwards |

None of them is an error: the run succeeds, and the skipped steps say why. When a day without
rows is a mistake that someone should look at, use **Check data** instead
([chapter 4](#rows-filter-sort-fill-and-check)): with *at least* 1 row and *Stop the table*, the
table stops, its exports don't run, and the run fails with exit code 1.

## 12. Running projects on a schedule

`tafl.exe`, next to `tafl-app.exe` in the Tafl folder, runs a project without the window: it
calculates the tables, writes the exports and runs the commands, as **Run project** (F5) does.
The Windows Task Scheduler can start it every day. It runs the project file as it is saved, so
save your changes first (Ctrl+S). It has no [protected view](#projects-from-other-people): you
start it on purpose, for one project, so it calculates at once.

### The command line program

Open a command prompt in the Tafl folder (type `cmd` into the address bar of Explorer and press
Enter) and run the demo:

```
tafl.exe run examples\demo.tafl
```

It prints each table as soon as it is calculated: each step with the size of its data and the
time, and messages below it (`i` information, `!` warning). Shortened:

```
Customers
  ✓ 1. Import customers.xlsx (Kunden)   6 rows × 3 columns   0.00s
          i Sheet 'Kunden'
  ✓ 2. Rename Kundennr → CustomerNo, Ort → City   6 rows × 3 columns   0.00s
  ✓ 3. Clean text: Name   6 rows × 3 columns   0.00s
Orders
  ✓ 1. Import orders.csv   200 rows × 5 columns   0.01s
          i Encoding utf-8, delimiter semicolon, decimal comma
  …
  ✓ 9. Export to orders.xlsx (Orders)   156 rows × 11 columns   0.03s
          i Wrote 156 rows to C:\Tools\Tafl\examples\output\orders.xlsx (sheet 'Orders')
  …
Revenue by customer
  …
Done in 0.15s
```

The marks: `✓` worked, `✗` failed (the message follows below), `–` skipped (with `--preview`: an
export or command that didn't run), `·` not run because of an earlier error, `○` turned off.
A line break in a table's name, in a table's own error, in the reason why a table was skipped, in
the line of a step, such as a column name over two lines from a CSV header or a formula over two
lines, and in a parameter's name or value in the list of parameters at the start shows as `⏎`
(`\n` where the marks are `OK` and `ERR`), so that each stays on its line; the further lines of a
message below a step are indented. A line break in a parameter's name, which only a project file
edited by hand can have, shows as `⏎` in the warning and in the error about it too, and so does
one in an item of `--set` without `=`, in its error (as `\u23ce` where the console can't show it).

| Command | What it does |
|---|---|
| `tafl.exe run PROJECT` | Calculates all tables and runs the exports and commands. |
| `… --table NAME` | Runs only this table and the tables it uses, with their exports and commands. Several `--table` for several tables. |
| `… --preview` | Calculates only: exports and commands say "(runs only when the project is run)" and write nothing. |
| `… --set Name=value` | Gives a parameter another value for this run ([chapter 7](#7-parameters)). |
| `tafl.exe show PROJECT --table NAME --step N --rows 20` | Prints the steps of a table and the first 20 rows after step N (without `--step`: the last step). It takes `--set` too. |
| `tafl.exe plugins` | Lists the plugins and their actions ([chapter 13](#13-plugins)). |
| `tafl.exe catalog` | Lists every action with its settings, and the connection types. `--json` writes them for programs (see below). |
| `tafl.exe --help`, `tafl.exe run --help` | The commands, or the options and exit codes of one. |
| `tafl.exe --version` | Prints the version. |

For example, `tafl.exe run examples\demo.tafl --table "Revenue by customer"` also runs *Orders*
and *Customers*, which that table uses, and writes their exports too. And
`tafl.exe show examples\demo.tafl --table Orders --step 4 --rows 5` shows the first 5 rows after
the Lookup step: handy on a server where you don't open the window.

In PowerShell, write `.\tafl.exe`, and put `&` before a program path in quotes:
`& "C:\Tools\Tafl\tafl.exe" run "C:\Reports\report.tafl"`.

Programs that write or check project files, such as an editor or a script that makes projects,
ask `tafl.exe catalog --json` what this Tafl can run: every action with its settings, the
columns a step adds, the connection types and the formula functions, with the plugins it loads.
It writes JSON in ASCII only, so that no pipe changes a character. [The catalog](catalog.md)
describes the format.

### Exit codes

| Exit code | Meaning |
|---|---|
| 0 | Done. Tables that are turned off, or that skipped their rest ([chapter 11](#11-days-without-data-and-a-daily-inbox)), count as done. |
| 1 | A step failed; the output shows which. Tables without errors still ran, with their exports. |
| 2 | Nothing ran: the project file doesn't exist ("Error: There is no project file …") or can't be opened (for example with two tables of one name), `--table` or `--set` names no table or parameter of the project, or an option is wrong. |
| 3 | The run stopped before its end, usually because the computer ran out of memory. The output and the file `%LOCALAPPDATA%\Tafl\tafl.log` say at which step. What ran before it stays done; the steps after it did not run. |
| 130 | Stopped with Ctrl+C, also right after the start. The output shows what ran before the stop. |

`tafl.exe show` has the same codes without 3: 0 also for a table that is turned off, 1 when the
table has an error. `tafl.exe plugins` and `tafl.exe catalog` end with 1 when a plugin failed to
load; `catalog` also when an action of a plugin can't be described.

The exit code of the last command: `echo %ERRORLEVEL%` in a command prompt, `$LASTEXITCODE` in
PowerShell.

### Keep the output in a log file

`tafl.exe` keeps no log of a run: what it prints is all there is. Only a run that stops without a
word (exit code 3) also writes one line to `%LOCALAPPDATA%\Tafl\tafl.log`. A batch file sends the
output to a file. Save these lines as `C:\Reports\report.bat` (in Notepad: **Save as type**: **All files**):

```bat
@echo off
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% report.tafl >> "C:\Logs\report.log"
"C:\Tools\Tafl\tafl.exe" run "C:\Reports\report.tafl" >> "C:\Logs\report.log" 2>&1
```

- `set PYTHONIOENCODING=utf-8` writes the log in UTF-8, with the marks as on the screen. Without
  it, the log gets `OK` and `ERR` instead of `✓` and `✗`, and characters outside the Windows code
  page become `?`.
- The `echo` line puts the date and time before each run. `>>` adds to the end of the log, and
  `2>&1` adds the lines that start with "Error:" and "Warning:" too.
- Keep the quotes around the paths: without them, a path with a space (a folder `My Reports`) is
  split, and the run fails.
- The folder `C:\Logs` must exist. The batch file ends with the exit code of `tafl.exe`.

Each line reaches the log at once, so after a crash the log shows how far the run got.
Double-click the batch file to test it, then open the log.

### Set up the Windows Task Scheduler

1. Open the **Task Scheduler** (type its name into the Start menu).
2. On the right, under **Actions**, click **Create Basic Task…**.
3. **Name**: for example `Tafl report`.
4. **Trigger**: **Daily**, then the time (e.g. 06:00) and **Recur every** 1 days.
5. **Action**: **Start a program**. **Program/script**: `C:\Reports\report.bat`. **Start in**:
    `C:\Reports` (Tafl doesn't need it, but other commands in the batch file may).
6. Tick **Open the Properties dialog for this task when I click Finish**, then **Finish**.
7. On the **General** tab, choose when the task may run:
    - **Run only when user is logged on**: the simplest. A console window shows during the run.
    - **Run whether user is logged on or not**: also when nobody is signed in, without a window.
      Windows asks for the account's password and stores it (Tafl never sees it). Mapped drives
      such as `S:` don't exist then: use paths like `\\server\share\orders.csv` in the project and
      the batch file.
8. Click **OK**.

When a scheduled task or another program starts `tafl.exe run` without a console, the run shows no
console window either: the programs that its steps start share a console without a window.
Python's own `python.exe -m tafl` does the same in a source install. The `python.exe` of a virtual
environment and the `tafl.exe` that pip installs are launchers: Windows gives them a console window
before Tafl starts.

To test it, right-click the task and choose **Run**. Then look at the log and at the column
**Last Run Result**: `0x0` is exit code 0, `0x1` is 1, `0x2` is 2, `0x3` is 3. Windows may show its own words
for the number (for `0x2`, "The system cannot find the file specified"); go by the number.

The task runs with the rights of its Windows account. SQL Server connections sign in with that
account ([chapter 8](#8-databases)), and it must be able to read the input files and write the
exports. `tafl.exe` loads the plugins of that account's `%APPDATA%\Tafl\plugins`: for another
account, add `set TAFL_PLUGINS=C:\Tafl plugins` to the batch file ([chapter 13](#13-plugins)).

### Parameters in a scheduled run

A daily project usually takes its day from a parameter with a formula, for example `Day` =
`=TODAY() - 1` ([chapter 7](#7-parameters)). The formula is worked out anew for every run.

To run another day once, for example after a failed run, add `--set`. The output then starts with
the values the run used:

```bat
"C:\Tools\Tafl\tafl.exe" run "C:\Reports\monthly.tafl" --set Day=2026-02-28 >> "C:\Logs\monthly.log" 2>&1
```

```
Parameters
  {Day} = 2026-02-28
  {Month} = 2026-02
  {Limit} = 1000
```

In a batch file, write every `%` of a `--set` value as `%%`:
`--set "Month==STRFTIME(TODAY(), '%%Y-%%m')"`. With a single `%`, the Windows command processor
takes `%Y-%` for a variable of its own, and the parameter gets a wrong value without an error.

### When a scheduled run fails

Open the log: the failed step has a `✗`, with the message below it. Fix the cause, then start the
task again with **Run**. The most common cause is a file that is open in Excel:

```
  ✗ 4. Export to daily orders.xlsx (Orders)   0.03s
          daily orders.xlsx is open in another program (e.g. Excel): close it and run again
```

The old file stays as it was, and the steps after the export don't run: in the inbox example of
[chapter 11](#11-days-without-data-and-a-daily-inbox), the files stay in `inbox` for the next
run. Other tables still write their exports, so a run with exit code 1 may have written some
files: the log says which.
[Chapter 14](#14-troubleshooting) lists more messages.

## 13. Plugins

This chapter is for people who write Python. Every action in Tafl, from **Import CSV / text
files** to **Move files**, is a plugin, and your own actions are a Python file away.

### Where plugins go

- Put a `.py` file into `%APPDATA%\Tafl\plugins`. The folder doesn't exist at first: type
  `%APPDATA%` into the address bar of Explorer and press Enter, then create the folder `Tafl` and
  in it the folder `plugins`. **Help → Plugins…** shows the full path.
- Or into a folder named in the environment variable `TAFL_PLUGINS` (several separated by `;`).
- For one command line run: `tafl.exe --plugins FOLDER run PROJECT` (the option goes before
  `run`).

A folder with an `__init__.py` is a plugin too; names that start with `_` or `.` are left out.
Restart Tafl after you add or change a plugin. **Help → Plugins…** lists every plugin with its
actions (`[category, id, version]`), the errors of plugins that failed to load, and the plugin
folders. When one fails, the status bar says "1 plugin problem(s): see Help → Plugins", and
everything else keeps working. `tafl.exe plugins` lists the same, with exit code 1 when a plugin
failed to load.

### A small plugin

This action puts a text in front of the values of some columns. Save it as `prefix.py` in the
plugin folder:

```python
import polars as pl
from tafl.api import P, action, col


@action(
    "my.prefix",                  # unique id, stored in project files
    "Add a prefix",               # name shown in the app
    category="Text",
    params=[
        P.Columns("columns", "Columns", required=True),
        P.Text("prefix", "Prefix", default="#"),
    ],
    summary=lambda p: f"Prefix {', '.join(p.columns)} with {p.prefix}",
)
def add_prefix(df, p, ctx):
    """Puts a text in front of every value. (Shown as help in the app.)"""
    return df.with_columns(
        (pl.lit(p.prefix) + col(c).cast(pl.String)).alias(c) for c in p.columns
    )
```

After a restart, **+ Add step** → **Text** has **Add a prefix**. Its settings are built from
`params`: **Columns** (required, so with a `*`) and **Prefix**. The docstring is the help text
below the settings, and `summary` is the line in the step list, for example "Prefix CustomerNo
with C-". A
category that Tafl doesn't have gets a submenu of its own.

### Rules for plugins

- Import only from `tafl.api` (and other libraries), never from other plugins.
- Take the columns that settings or the data name with `col(name)` or `cols(names)` from
  `tafl.api`, as the example does, never with `pl.col(name)` or as names in text: Polars reads `*`
  as all columns and a name that starts with `^` and ends with `$` as a pattern. Import them by
  name (`from tafl.api import P, action, col`): `from tafl.api import *` leaves them out. Polars'
  own Series methods (`s.str.…`, `s.dt.…`) look a Series up by its name too, and stop with
  "IndexError" for such a name: work on `s.alias("value")` and give the result its name back with
  `.alias(s.name)`. The functions of `tafl.api.dtypes` take a Series of any name.
- When an action's settings change, raise `version=` and add `migrate=`, a function that converts
  the settings older projects saved, so they keep working.
- Exports and commands (`kind="export"` or `kind="command"`) run only when the project runs.
- `raise ActionError("...")` for a problem the user can fix: the message shows on the step.
  `raise SkipRest("No new orders")` ends the table at this step without an error, as in
  [chapter 11](#11-days-without-data-and-a-daily-inbox). Both come from `tafl.api`:
  `from tafl.api import ActionError, SkipRest`.
- An action whose steps add columns with fixed names declares them with `adds_columns=`, for
  programs that read `tafl.exe catalog --json` ([chapter 12](#the-command-line-program)). An
  import built with `source_params` uses `adds_columns=source_columns()`, which declares *File*
  and *Path*. A column of your own is an `AddedColumn` from `tafl.api`, for example
  `AddedColumn("File", "text", when={"source": "folder", "file_column": True})`: the column is
  there only when each setting in `when` has its value, here when **Read** is **All files in a
  folder** and **Add a column with the file name** is on.

The README's section [Writing a plugin](../README.md#writing-a-plugin) has more,
for example how exports write files safely and how to test an action.

### Plugins in the download

The Windows download has Python with only the libraries Tafl itself uses: Polars, DuckDB, PyArrow,
fastexcel, XlsxWriter, lxml, pyodbc, Send2Trash, tzdata, PySide6 and the standard library.
`README.txt` in the Tafl folder has the exact list; other libraries are not included.

A project that uses a plugin needs it wherever it runs: on another PC, and for a scheduled task
under another account. Without it, the step says "Unknown action: my.prefix", and a run fails
with "Unknown action 'my.prefix'. Is the plugin that provides it installed?". The step is kept as
it is, so the project works again once the plugin is there.

Plugins are ordinary Python code that runs with your rights when Tafl starts: add only plugins
you trust.

## 14. Troubleshooting

Where Tafl reports a problem, and the common messages with what to do.

### Where errors show

A step with an error is red, and so is the dot of its table. Click the red step: the data panel
says "Step 6 has an error:" with the message, and the settings show it in a red box. The steps
after it are not calculated: they say "An earlier step has an error. Click the red step to see
it." A table that uses this table gets an error too as soon as it is calculated: "Table 'Orders'
has an error: …". Fix the first red step, and the others follow. **Problems** in the
[Find panel](#the-find-panel) lists the steps with errors and warnings, and the incomplete and
waiting ones, of all tables at once.

In this example, the formula of *Gross* says `[Nett]` instead of `[Net]`: "Formula error in
[Gross]: column [Nett] not found (did you mean [Net]?)". **Write [Net]** below the formula
corrects it with one click ([chapter 5](#5-formulas)).

![A step with an error: it is red, and the message says what is wrong](guide/error-step.png)

After a run, **Run results** say "Run finished at …: 3 tables, 2 with errors" in red, and the
status bar says "Run finished with errors — see Run results". A table with an error shows its
message, the failed step, and the steps after it as "not run (earlier error)": their exports
didn't run. Tables without errors ran completely, with their exports. Double-click a line to go
to that step, while the project of that run is open.

![Run results with an error: which table and step failed, and the steps that did not run](guide/error-run-results.png)

On the command line, the failed step has a `✗` with the message below it, and the run ends with
"Failed in …" and exit code 1.

### Common messages

| Message | What to do |
|---|---|
| "Protected view: nothing is calculated until you trust this project." | Not an error. Read the project, then click **Trust this project** in the bar at the top ([Projects from other people](#projects-from-other-people)). |
| "Not complete yet: fill in Other table, …" (a grey-blue step, *incomplete*) | Fill in the settings it names. A run counts an incomplete step as an error. |
| "Waits for “Orders”, whose step 9 is not complete yet" (a grey-blue table, *waiting*) | Fill in that step of the other table. |
| "This step runs when you run the project (F5). Nothing is written while you edit." | Not an error: exports and commands run only with **Run project** (F5) or **Run this table** (Shift+F5). |
| "File not found: C:\Reports\data\orders.csv", "Folder not found: …" | Check the path. Paths are relative to the project file: a project moved without its data no longer finds them. **File → Save as** keeps paths pointing at the same files. |
| "No files named orders_*.csv in C:\Reports\daily-inbox\inbox" | If an empty folder is normal on some days, choose **When there are no files**: **Skip the rest of the table** ([chapter 11](#11-days-without-data-and-a-daily-inbox)). |
| "Only 300 MB of memory is free on this computer, so this step did not start" | Tafl doesn't start a step with under 512 MB free, even after it has let go of its stored results: a program without memory ends at once. Close other programs, then calculate again. |
| "Tafl stopped the last time" (when the window opens) | The window ended without an error message during a calculation, and the text says at which step. The usual cause is too little memory: close other programs, then look at that step. |
| "The table has no rows; it must have at least 100 rows" | A **Check data** step stopped the table: look at its input, for example a file with only its header row. If such a day is normal, change the check, or choose **Only warn** ([chapter 4](#rows-filter-sort-fill-and-check)). |
| "daily orders.xlsx is open in another program (e.g. Excel): close it and run again" | Close the file and run again. The old file stays as it was. |
| "Formula error in [Gross]: column [Nett] not found (did you mean [Net]?)" | Correct the formula. [Chapter 5](#5-formulas) lists the common mistakes. |
| "No suitable SQL Server ODBC driver is installed: install 'ODBC Driver 18 for SQL Server' (or 17) from Microsoft." | Install the driver (your IT department may have to). "The ODBC driver '…' is not installed": empty the connection's **ODBC driver** to use driver 18 or 17. |
| "The table has 2,000,000 rows, but an Excel sheet holds at most 1,048,575 below its header row: filter the table, or export it to a CSV file" | Filter the table, or export it to a CSV file. |
| "Excel files hold dates from 1900-01-01 to 9999-12-31 23:59:59.999 (earlier ones are shown as ##### or as another day). Dates outside: When has 1 (e.g. 1899-12-31). …" | The export stopped before it changed a file. Change the columns it names to text before the export (**Change type / format**), or correct such dates where they come from ([Export a formatted Excel file](#export-a-formatted-excel-file)). A workbook of the 1904 date system, whose sheet the export replaces, says "This workbook holds dates from 1904-01-01 …". |
| "This step was saved by a newer version of 'Import CSV / text files' (v4); this app has v3." | Update Tafl: a newer version saved the project. |
| "Opened report.tafl — 2 step(s) were updated to newer action versions; save to keep this" (status bar) | Not an error: steps saved by an older Tafl were brought up to date. Save to keep this. |
| "Unknown action 'my.prefix'. Is the plugin that provides it installed?" | Install the plugin ([chapter 13](#13-plugins)). |
| "Setting 'delimeter' is not known (did you mean 'delimiter'?): it has no effect" (a warning) | The project file has a setting that the action doesn't have, e.g. misspelled in a file written by hand or by a program. The step runs as if the setting weren't there, with its default. Correct the name in the file (here to `delimiter`). In a list: "Conditions, row 2: setting 'colum' is not known …". In the settings of a connection: "Connection 'Sales': setting 'sever' is not known …", on each step that uses it. |
| "Checks, row 1: "at most 2 rows" is not a row of settings: a row with the defaults is used" (a warning) | A row of a list in the project file is a text (or a number, a list) where the row's settings belong. The step uses a row with the defaults there. Write the row's settings in the file, or set them in the step's settings in the app. |
| "First row has the column names: "maybe" is not true or false" | A setting that is on or off (a check box) holds another value in the project file, e.g. written by hand or by a program. Tafl reads `true`, `false`, the texts "true", "yes", "1", "false", "no", "0" and the numbers 1 and 0; nothing or an empty text is the default. Write one of them in the file, or set the check box in the step's settings in the app. In the settings of a connection: "Connection 'Sales': Trust the server certificate: …", on each step that uses it; **Test connection** shows it too and doesn't connect. |
| "Step is on: "maybe" is not true or false" | The project file says with another value than `true` or `false` whether a step is on (`"enabled"`), e.g. written by hand or by a program. Tafl reads it by the rule of a setting that is on or off (above) and runs nothing with a guess: the step stops, and the steps after it don't run. For a table, its first step says "Table is on: …", and the tables that use it have an error. Write `true` or `false` in the file, or turn the step or table on or off in the app. |
| "Find: '2026-10-25 02:30' happens twice in the time zone of column 'Ordered' (Europe/Berlin): a clock change repeats it" | **Filter rows**, **Fill empty values** and **Replace** (*Whole cell value*) read a typed date-time in a column with a time zone as the local time of that zone, as the grid shows it. When the clock goes back, that time happens twice; when it goes forward, a time is skipped ("… doesn't happen …: a clock change skips it"). It is not one moment, so the step stops. Type another time, or find one of the two moments with **Filter rows by formula** and the offset: `[Ordered] = '2026-10-25 02:30:00+01:00'`. In **Filter rows** and **Fill empty values**, the message starts with the time. |
| "'2025-01-01 08:30' has a time of day, but column 'Day' holds dates: use the date alone, or make the column date-times first (Change type / format)" | **Filter rows**, **Fill empty values** and **Replace** don't drop the time of a typed date-time. Type the date alone, or change the column to date-times before the step. |
| "Column “Due”: 1 value is outside the dates that Tafl takes in, the years 1 to 9999: e.g. 10000-01-01. …" | The value is outside the ranges that Tafl takes in ([chapter 15](#15-tafls-ranges-and-known-limits)). Correct it where it comes from. At an import of Parquet files or from a database, **Cut them to the limit** under the message cuts such dates and exact decimals instead, with a warning in each run. |
| "Column “At”: Tafl's rules of the time zone America/Vancouver are older than its current rules, and give other local times in some periods. …" | A value is in a period in which Tafl's rules of that zone would give a local time up to one hour off ([What Tafl takes in](#what-tafl-takes-in) lists the zones and periods). The end of the message says what to do: at an import, save the column in UTC, or as date-times without a time zone, where it comes from; at a later step, such as **Append** or **Aggregate**, change the columns of that zone to *Date and time* with **Change type / format** before the step. **Merge** says the same for its key where the other table's key has no time zone or holds dates, and else to save the key in UTC where it comes from. |
| "When: the format 'TT.MM.JJJJ' has letters that are no codes: T, J. …" | Use Excel's codes, such as `dd.mm.yyyy`, and put other text in quotes (`"Uhr"`) ([Change type / format](#columns-names-order-types-pivot-and-unpivot)). |
| "The project file two.tafl can't be opened: the tables “Orders” (t1) and “Orders” (t2) have the same name. …" | The file was written by hand or by a program. Open it in a text editor, rename one of the tables (its `"name"`), and open it again. |
| "“report.tafl” has changed since it was opened or saved here, for example in another window." (when you save) | **Save anyway** replaces the other changes. To keep both, click **Cancel** and use **File → Save as**. |
| "Windows protected your PC" (when Tafl starts) | Click **More info**, then **Run anyway** ([chapter 1](#1-getting-started)). |
| "The clipboard holds no text. Copy some data, then press Ctrl+V here." (in a data sheet) | The clipboard is empty, or it holds something else, such as a picture. Copy the data again. |
| "“budgets.xlsx” has changed since Tafl wrote it." (**Edit in sheet**) | The file was changed outside Tafl, or copied with a new time. Saving the sheet replaces those changes: see [Edit in sheet](#edit-in-sheet). |
| "The project is running: save when the run has finished." (in a data sheet) | Wait for the end of the run, then save again. |

### Things that look wrong but are not

- **An export wrote nothing.** Exports and file commands run only when you run the project (F5).
  While you edit, they say **on run**.
- **Grey steps that say "skipped".** A day without files or rows
  ([chapter 11](#11-days-without-data-and-a-daily-inbox)); the step's settings say why. A table
  that uses a table that is turned off is *skipped* too.
- **The output file has old data.** Its export was skipped, or said "Not exported: the table is
  empty". Look at Run results.
- **A file changed, but the data didn't.** **Reload data** (Ctrl+R) reads files and databases
  again ([Running a project](#running-a-project)).
- **The numbers or dates of a data sheet are text.** A sheet never guesses: a **Change type /
  format** step converts them ([Text stays text](#text-stays-text)).

### Unexpected errors and the log file

An error that Tafl doesn't expect shows a dialog "Unexpected error" with a short message; the
details are under **Show Details...**. Each error is shown once, and all of them go to the log
file, `%LOCALAPPDATA%\Tafl\tafl.log`: **Help → Open log folder** opens its folder. When the log
reaches 1 MB, the older entries move to `tafl.log.1` (up to `tafl.log.3`). The command line
writes there only when a run stops without an error message ([chapter 12](#12-running-projects-on-a-schedule)).

### Reporting a problem

Open an issue on [GitHub](https://github.com/xv8mna/tafl/issues) with:

1. what you did, what you expected, and what happened,
2. the version (**Help → About Tafl**),
3. the log file, for an unexpected error,
4. if you can, a small project with data that shows the problem.

Check the files before you attach them: a `.tafl` file contains file paths, server and database
names and the values picked in the filter pane, and the log can contain paths and values from
error messages.

Report security problems privately: the [Security](https://github.com/xv8mna/tafl/security) tab
of the repository → **Report a vulnerability**.

## 15. Tafl's ranges and known limits

Tafl takes in only values that it knows, has tested and handles right. Where a value is outside,
a step stops with a message that says so: no value changes without a message. This chapter lists
what Tafl takes in, what happens with a value outside, and the limits that are known.

### What Tafl takes in

| Values | What Tafl takes in |
|---|---|
| Dates and date-times | The years 1 to 9999. A date-time with a time zone is inside when its moment in UTC and its local time are: 9999-12-31 20:00 in UTC is 10000-01-01 05:00 in Tokyo, so it is outside in a column in Tokyo. |
| Date-times with a time zone | Not in a period in which Tafl's rules of the zone are older than the current rules and give another local time: in America/Vancouver, for example, each winter from November 2026 on. The zones and periods are listed below the table. |
| Date-times in nanoseconds (9 digits after the seconds) | 1677-09-22 to 2262-04-10. Where a step makes a value beyond them, the column holds microseconds (6 digits) instead, when no value has digits below a microsecond; else the step stops. **Fill empty values** and **Replace** keep such a typed value in nanoseconds ([Known limits](#known-limits)). |
| Time spans | Up to 10,000 years either way (3,652,425 days). |
| Decimal numbers | Up to 1.7976931348623157e308, and other than 0 at least 2.2250738585072014e-308. A decimal number keeps about 15 significant digits: a typed value with more, which would find other rows or fill in another value, stops the step. Decimal numbers of 32 bits, which only plugins make: up to 3.4028235e38, and other than 0 at least 1.1754944e-38; they keep about 7 significant digits, and a typed value beyond them, or with more digits than they keep, stops the step. |
| Exact decimals | Up to 38 digits, decimal places included. |
| Whole numbers in formulas | Within the type of the result: up to 9,223,372,036,854,775,807, or 38 digits with `CAST(… AS HUGEINT)`. |
| Numbers you type into the settings of a step, and fixed parameters | At most 1,000 digits before the decimal separator and 1,000 after it, written out (`1e400` has 401). |
| Column names | At most 1,000 characters, without control characters other than tabs and line breaks. |
| Names and ids in a project file | Names of the project, tables, groups, parameters and connections of at most 1,000 characters; ids of at most 64 characters, and table ids of `t` and at most 18 digits. |
| Formulas | At most 1,000,000 characters, nested at most 800 levels deep (about 800 additions in a row, or functions inside each other), and numbers of at most 38 digits. |
| Steps | At most 1,000 formulas in one **Calculate columns**, and 4,000 conditions in one **Filter rows**. |
| Excel files | 32,767 characters in a cell (an emoji counts as two): longer texts and column names are cut, with a warning. Sheet names of 1 to 31 characters (spaces at their start and end don't count), in which an emoji or another character beyond U+FFFF counts as two, as in Excel. Dates and date-times from 1900-01-01 to 9999-12-31 23:59:59.999, in a workbook of the 1904 date system from 1904-01-01: **Export to Excel file** stops at others, but writes a date-time after 9999-12-31 23:59:59.999, such as 23:59:59.9999999, as 23:59:59.999. |

**Time zones whose rules in Tafl are older.** Polars, which works out the local times that the grid
shows, has its own copy of the rules of the time zones. Where the rules of a zone changed after that
copy, its local times are up to one hour off in some periods, so a value in such a period stops the
step: "Column “At”: Tafl's rules of the time zone America/Vancouver are older than its current
rules, and give other local times in some periods. 1 value is in such a period, e.g. 2026-12-01
20:00:00 in UTC (the period from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC). Save the column
in UTC, or as date-times without a time zone, in the file". The periods are:

- each winter from 1 November 2026 to 2099, from the first Sunday of November to the second Sunday
  of March: America/Vancouver, America/Edmonton, America/Winnipeg, America/Inuvik,
  America/Yellowknife, America/Rainy_River, Canada/Pacific, Canada/Mountain and Canada/Central;
- from 1 November 2026 to 14 March 2027: America/Havana and Cuba;
- from 20 September 2026 on, nearly all year: Africa/Casablanca and Africa/El_Aaiun;
- since 2022, the hour of each clock change (00:00 to 01:00 in UTC on the last Sundays of March and
  October): Europe/Chisinau and Europe/Tiraspol;
- on 31 March 1965 and for an hour on 1 March 1966, in the zones of Brazil: America/Araguaina,
  America/Bahia, America/Belem, America/Boa_Vista, America/Campo_Grande, America/Cuiaba,
  America/Eirunepe, America/Fortaleza, America/Maceio, America/Manaus, America/Noronha,
  America/Porto_Acre, America/Porto_Velho, America/Recife, America/Rio_Branco, America/Santarem,
  America/Sao_Paulo, Brazil/Acre, Brazil/DeNoronha, Brazil/East and Brazil/West;
- other days and summers of the past: America/Bogota a day in May 1992, America/Tijuana (also
  America/Ensenada, America/Santa_Isabel and Mexico/BajaNorte) in 1953 and from 1961 to 1975,
  Asia/Tehran and Iran a day in May 1979, Europe/Dublin and Eire from 20 September to 4 October
  1925, and CST6CDT, EST5EDT, MST7MDT and PST8PDT before 18 November 1883 and in parts of some
  years up to 1966.

Keep such date-times in UTC, or without a time zone, where they come from: the setting **Values
outside Tafl's ranges** of an import doesn't cut them, and the step stops. In a folder of files,
the message names the file of the value ("… e.g. 2026-12-01 20:00:00 in UTC from b.parquet …"),
and where that file has the column without a time zone, it says to save the column without a time
zone in all the files, or in UTC in all of them. Date-times inside lists, arrays and records, which
Parquet files and plugins can have, are checked too, at any depth, and the message names the
column. Where such values come from a plugin, through its step at the start of a table or its
connection in **Import from database**, the message ends "Read the column in UTC, or as date-times
without a time zone, from the database or the plugin of this step".

Each step checks the data that it makes, so a step that puts such a value into a column of these
zones stops too: for example **Merge**, **Append** or **Unpivot** with dates or date-times of
another column or table, *Average* and *Median* in **Aggregate** and **Pivot**, or a step of a
plugin. Then the message says what to do: change the columns of that zone that the step uses, also
those of other tables, to *Date and time* with **Change type / format** before the step. That type
has no time zone and keeps the local times that the grid shows; 'now', 'today' and date-time
parameters are then this PC's time. The message of **Merge** is about its key: where the other
table's key has no time zone or holds dates, change this key to *Date and time* before the step,
as above; where the other key has another time zone, also UTC, save this key in UTC in its file
instead, or read it in UTC from its database or plugin.

A date-time typed into **Fill empty values**, or into **Replace with** of **Replace**, for a column
of such a zone stops the step too when it is in such a period: "'2026-12-01 12:00' (column 'At')
is in a period in which Tafl's rules of the time zone America/Vancouver are older than its current
rules and give other local times: from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC. Before
this step, change the column with Change type / format to Date and time, which has no time zone and
keeps the local times that the grid shows (then 'now', 'today' and date-time parameters are this
PC's time)". So do a date-time parameter there, and `now` and `jetzt` in **Fill empty values**,
where their moment is in such a period. In **Filter rows** and in **Find** of **Replace**, a typed
local date-time in such a period stops the step only within two hours of the period's start or
end; elsewhere it finds the same rows as by the current rules. A date-time parameter and a
date-time with its offset, such as `2026-11-01 09:30Z`, are compared there as the moments they
are, as are `now` and `today` in **Filter rows**. `today` is the start of the day by the zone's
current rules: **Filter rows** never stops for it, and **Fill empty values** writes it, or stops
where it is in such a period ("'today' (column 'At') is in a period in which …").

In America/Winnipeg, America/Rainy_River, Canada/Central, America/Havana and Cuba, in the zones of
Brazil and in Europe/Dublin and Eire, formulas have older rules too
([Known limits](#known-limits)). For these zones, the messages that name UTC as a way out, those
of imports, of a folder of files and of **Merge**, add "(formulas such as timezone() have the older
rules of this time zone too)", and those of imports put date-times without a time zone first.

Tafl checks values where they come in and where a step makes new ones: in the imports, in the
values you type into the settings of a step, in parameters, in formulas, and in **Change type /
format**, **Fill empty values**, **Replace**, **Aggregate**, **Pivot** and the steps that name new
columns. Date-times of the zones above are checked in the data of every step.

### Values outside the ranges

A value outside these ranges stops the step that brings it in or makes it. The message names the
column, an example and how many values are outside, for example "Column “Due”: 1 value is outside
the dates that Tafl takes in, the years 1 to 9999: e.g. 10000-01-01". Correct such values where
they come from, or change the step: a shorter name, a formula written in another way, several steps
instead of one that is too big ("split it into several steps").

In a few places, such values come in as text, with a warning, so that none of them changes: the
type detection of CSV files and of database text columns keeps a column with a date outside the
years 1 to 9999, or with a number of more than 38 digits, as text ("Day stays text: its dates are
outside the years 1 to 9999 that Tafl takes in, e.g. '0000-12-31'"), and **Import Excel files**
keeps a column with a date after 9999 as text, such as a column of IDs with a date format.

**Cut them to the limit.** At **Import Parquet files** and **Import from database**, you can decide
that dates and exact decimals outside the ranges are cut to the limit instead. Choose it in the
step's setting **Values outside Tafl's ranges**, or click **Cut them to the limit** under the step's
error (one step of **Undo** takes it back):

- *Stop the step* (the default, also for steps saved by earlier versions): the step stops, as above.
- *Cut them to the limit, with a warning*: dates before the year 1 become 0001-01-01, dates after
  9999 become 9999-12-31, date-times 9999-12-31 23:59:59.999999. With a time zone, a date-time
  becomes the first or the last moment that is inside both in UTC and in the local time, such as
  9999-12-31 18:59:59.999999 in America/New_York. Exact decimals are rounded, half away from zero,
  to as many decimal places as fit into 38 digits. A whole part of more than 38 digits can't be
  cut: the step stops.

The choice is stored in the step. The step warns in each calculation and in each run (in Run results,
and with `!` on the command line), for example "3 values of [Due] were cut: 1 to 0001-01-01 and 2 to
9999-12-31" or "1 value of [Amount] was rounded to 8 decimal places, to fit into the 38 digits of an
exact decimal". Values that Tafl makes itself, in a formula or another step, are never cut: change
the formula or the step.

Anything outside these ranges is a wish for a later version: [Reporting a problem](#reporting-a-problem)
says where to send it.

### Known limits

These limits are known. Each one says what happens, and what to do where there is a way.

**Dates and times**

- Formulas (DuckDB) have older rules of their own for America/Winnipeg, America/Rainy_River,
  Canada/Central, America/Havana and Cuba, for the zones of Brazil in 1965 and 1966, and for
  Europe/Dublin and Eire in 1925. In the periods of these zones
  ([What Tafl takes in](#what-tafl-takes-in)), `timezone()` and `AT TIME ZONE` give a local time one
  hour off, without a message: 12:00 in UTC on 1 January 2027 gives 06:00 for Winnipeg, where the
  current rules give 07:00, and 07:00 for Havana, not 08:00. In these zones, keep local times as
  date-times without a time zone where they come from, instead of making them with a formula. In
  all other zones, formulas give the local times of the current rules from 1900 to 2100.
- A local time typed for a column of a zone with such periods, in **Fill empty values**,
  **Filter rows** or **Replace**, is read by Tafl's older rules in the hour that they repeat or
  skip: 01:30 on 1 November 2026 in America/Vancouver stops with "… happens twice in the time zone
  of column 'At' (America/Vancouver): a clock change repeats it", although the current rules change
  no clock there, and 02:30 on 14 March 2027 stops with "… doesn't happen …". Type such a time with
  its offset, such as `2026-11-01 01:30-07:00`. A local time that only the current rules repeat,
  such as 03:30 on 25 October 2026 in Europe/Chisinau, is taken as the later of its two moments,
  without a message.
- Polars knows the clock changes of a time zone only up to the year 2099. From 2100 on, a local
  time in summer is one hour off: 12:00 in UTC on 1 July 2100 shows as 13:00 in Berlin, not 14:00
  (south of the equator, a local time in winter: 23:00 in Sydney, not 22:00); formulas know the
  summer time of those years. In America/Vancouver, America/Edmonton, America/Winnipeg,
  America/Inuvik, America/Yellowknife, America/Rainy_River, Canada/Pacific, Canada/Mountain,
  Canada/Central, Africa/Casablanca and Africa/El_Aaiun, a local time is one hour off all year
  from 2100 on: 12:00 in UTC on 1 January 2100 shows as 04:00 in Vancouver, not 05:00, and as
  13:00 in Casablanca, not 12:00. No check can find such values.
- **Import Parquet files** doesn't check dates and date-times inside lists and records against the
  years 1 to 9999 and the range of nanoseconds: a list with a date of the year 10000 comes in
  without a message, where a column of such dates stops the step.
- The check of date-times inside lists, arrays and records in the
  [time zones whose rules in Tafl are older](#what-tafl-takes-in) takes about 1 millisecond per
  column of 1,000 rows in each step for a column with a value on the first or last day of such a
  period but none in it, and more in a table of many such columns: 1,000 such columns take about 1
  second in each step, 4,000 about 7 seconds. With or without such a value, the check needs more
  memory in each step: about 2 times the size of the column, 4 to 5 times where the values reach
  over such a period (records about 3 times), and up to 8 times for lists inside lists.
- A date-time typed in quotes in a formula is read in this PC's time zone
  ([Writing a formula](#writing-a-formula)). The warning about it doesn't come for a text after `DATE`
  or `TIMESTAMP`, and it can come for a text that is meant for another column of the formula.
- In the hour that a clock change repeats, a date-time parameter in a formula, such as `[At] <
  {Now}`, is the second of its two moments, as a date-time typed there is. Alone in **Filter rows**,
  **Fill empty values** or **Replace**, it is the moment that it holds.
- **Merge with another table**: a key with a time zone in nanoseconds whose local time nanoseconds
  can't hold (within a day of 1677-09-21 or 2262-04-11) matches no key of a table without a time
  zone, and a full join with such a table's keys from before 1677-09-21 00:12:43 stops. Such values
  come only from Parquet files and plugins.
- **Add as step** from a card with more than 1,000 picked time periods: the quarter of date-times in
  nanoseconds that ends with the last nanosecond of 1969 can keep other rows in the step than on the
  card.
- **Import Parquet files**: a column whose time zone is an offset of minutes (`+05:30`) stops the
  step with a plain message, but a console that runs the project shows a technical crash text above
  it.
- **Fill empty values** and **Replace** keep a typed date-time beyond the nanoseconds (after
  2262-04-10 or before 1677-09-22) in a column of nanoseconds, where other steps make the column
  microseconds. A formula whose result holds such a value with digits below a microsecond, such as
  `[At]` for 2262-04-11 23:47:16.854775806, stops with a message; without such digits, the result
  holds microseconds: `[At]` for 2262-04-11 12:00 gives 2262-04-11 12:00:00,
  `CAST([At] AS VARCHAR)` gives `2262-04-11 12:00:00` and `YEAR([At])` 2262. For the first and the
  last nanosecond, 1677-09-21 00:12:43.145224193 and 2262-04-11 23:47:16.854775807, `[At]` stops
  with "… e.g. -infinity" or "… e.g. infinity", `CAST([At] AS VARCHAR)` gives `-infinity` or
  `infinity`, and `YEAR([At])` is empty. For other values before 1677-09-22,
  `CAST([At] AS VARCHAR)` stops with DuckDB's words "Date out of range in timestamp_ns conversion".
- A formula that adds an interval to date-times in nanoseconds, such as `[At] + INTERVAL 1 HOUR`,
  gives microseconds, without the digits below a microsecond and without a message:
  08:30:00.123456789 becomes 09:30:00.123456.
- With Python 3.12 (a source install), a fixed parameter written with a fraction of a minute,
  `2026-10-25T02:30.5`, is the date-time 02:30:00.5; with Python 3.14, which the download has, it
  stays text.

**Numbers**

- A formula compares and calculates in its own types: `[Rate] = 12345678901234567` on a column of
  decimal numbers matches 12345678901234568 without a message, and so does a fixed parameter with
  that many digits in a formula. **Filter rows** stops for such a typed value. Keep such long numbers
  in a column of text, and compare them as texts.
- A sum of whole numbers of 128 bits or of exact decimals of 38 digits, such as
  `SUM([Big]) OVER ()`, stops with "the result needs more than 38 digits, …" when its running total
  passes about 1.7·10^38, also where the final total would fit.
- A `CAST` beyond the range of its type keeps DuckDB's words, such as "Type INT64 with value …
  out of range for the destination type INT32". Some other formula messages keep DuckDB's words
  too, where Tafl can't tell for sure which value fails.
- In a column of binary values of which some are no text, a typed value without `0x` is the bytes
  of its text for *equals*, *is one of* and **Fill empty values**, but *contains*, *starts with* and
  *ends with* look for it in the hex text, such as `0xFF00`, so *starts with* `FF` finds no cell,
  but *starts with* `0xFF` does. Write binary values with `0x`.
- Columns of categories from a plugin: **Append** and **Unpivot** can warn although no value
  changes, and **Pivot** can order their new columns other than those of a text column.

**Files**

- CSV files: a quote out of place inside one line is left out without a message (`"end"a"b"`
  becomes `endab`); a value whose quote is never closed, but which a quote on a later line seems to
  close, is read as one value of several lines, as the rules of CSV say; at the end of the file, an
  unclosed quote loses its quote character; and values that hold the character `�` (U+FFFD) are not
  looked at. Have such files written again where they come from.
- A small, unusual or damaged Excel or Parquet file can end the program: see
  [An unsaved sheet is a draft](#an-unsaved-sheet-is-a-draft).
- **Import Excel files**: a value on Excel's day 0, which Excel shows as 1900-01-00, comes in as
  1899-12-31.
- **Import Excel files**: with **Row with the column names** `1` or `0`, the rows count from the
  first row with content. With empty rows above the table, the row that the message about Excel's
  day 60 names is then not the row that Excel shows: "first in row 4" for Excel's row 6, in a sheet
  whose table starts in row 3. With `2` or more, the rows are those of the sheet.
- **Import Excel files**: a column whose dates or date-times are all on 1899-12-30, 1899-12-31 or
  1904-01-01 comes in as times of day, as a column of Excel's times does: 1904-01-01 08:30 becomes
  08:30:00, and the date is lost. Where you need it, add it after the import with a formula, such as
  `DATE '1904-01-01' + [At]`.
- **Export to Excel file**: a format of only other invisible characters, such as a Hangul filler
  (U+3164), the Braille blank (U+2800) or a variation selector (U+FE0F), is not the default: it is
  written into the file as the format.
- **Export to Excel file** cuts spaces, also others such as U+00A0 and U+3000, from the start and
  end of a sheet name without a message. So **Replace only this sheet, keep the other sheets** can't
  replace a sheet whose name starts or ends with a space: it keeps that sheet and adds one whose
  name is without the space.
- Decimal numbers of 32 bits inside lists and records of a Parquet file keep the digits of their
  binary form.
- **Import Parquet files** of all files in a folder, with the cut: when a column becomes text because
  its type differs between the files, it holds the rounded digits.
- Wide files take their time: one CSV file of 5,000 columns about 30 seconds, a folder of two CSV
  files of 4,000 columns in two formats about 30 seconds, **Change type / format** of 4,000 columns
  of texts to numbers 7 to 9 seconds, more for numbers with an exponent, and **Replace**
  (*Whole cell value*) of 4,000 columns of numbers with a number that their type can't hold, such
  as `2` → `1,5` in whole numbers, up to 2 seconds.

**Databases**

- SQL Server's driver passes fractions of a second to the microsecond: a 7th digit is cut, with a
  warning ([Read a table or a query](#read-a-table-or-a-query)).
- On SQL Server, an import query that commits by itself keeps its changes
  ([Projects from other people](#projects-from-other-people)).
- **Export to database** (SQL Server) by keys with 7 digits of a second (`datetime2(7)`, `time(7)`,
  `datetimeoffset(7)`) can't use the table's index: 1,000 rows into a table of 2 million rows take
  1.4 to 2 seconds.
- A decimal number right below the rounding limit of a `decimal` or `smallmoney` column, such as
  -214748.36484999998 for a `smallmoney` column or 0.9994999999999999 for a `decimal(3,3)`, passes
  Tafl's check, which reads it by its shortest text, but SQL Server rounds it up: the export stops
  with a message of SQL Server or its driver, which names no column. A value at the limit itself,
  such as -214748.36485, gets Tafl's message.
- **Export to database** (SQL Server) with a key column of `geography` or `geometry`: such columns
  can't be keys. Every mode with key values stops by such a key with SQL Server's own message, such
  as "Invalid operator for data type. Operator equals equal to, type equals geography.", also for a
  valid value.
- A binary value that is no `hierarchyid` is written into such a column without a message, and the
  next import of that table stops. Binary values for an `image` column stop **Add the rows** with a
  message of the driver about memory; **Update the rows with the same key values, add the others**
  writes them.
- **Run SQL command**: when a statement fails after a `ROLLBACK` in the same batch, the step stops
  with SQL Server's message, and what the statements between the `ROLLBACK` and the error changed
  stays stored. On SQL Server before 2016, a `RETURN` in a batch skips the check of the step's
  transaction.
- SQL Server parameters: a procedure's default value and an ODBC `{call …}` take no parameter in its
  typed form; write the value in quotes there ([Parameters](../README.md#parameters) in the README).
- SQLite, keys of decimal numbers in a column of text: **Update the rows with the same key values**
  and **Delete the rows with the same key values** look for the number of a key, so they don't find
  rows whose key text is `Inf`, `-Inf`, or a number beyond 10^100 or below 10^-30, which SQLite can
  read as the number next to it. Most rows that 0.7.0 wrote for keys of 32-bit decimal numbers, with
  the digits of their binary form, are no longer found by such keys: **Update the rows with the same
  key values, add the others** adds them again, with the digits they show.

**The window**

- Time spans and binary values inside lists and records show as Python writes them, in the grid and
  with Ctrl+C.
- A pattern of the filter pane with letters that are new in Unicode 16, with `\w` or `\pL`, can keep
  other rows in a step than on the card: the regular expressions of formulas know Unicode 15.
- **Run results**: a double-click on the line of a table deleted since the run selects a new table
  that got its id and its name.
- A right-to-left mark or a NUL character in a table name stays in the one-line message about two
  tables of one name; a right-to-left mark turns the rest of the line around.
- In a source install, upper and lower case of table names follow the Python version: Python 3.14
  knows case pairs that 3.12 doesn't, such as `Ɤ` and `ɤ`. A project file with two such names opens
  with one version and not with the other.
- Two names or keys that differ only in a lone surrogate half, a broken character that only a
  program writes, count as one, and a file whose name has one doesn't open.
- Copying the text of a message box turns no-break spaces into spaces.
- **Stop** waits for a step that can't stop in its middle, such as a read from a network share that
  stalls.
- A formula has no limit of time or memory: **Stop**, or Ctrl+C in `tafl.exe run`, ends it.

**The command line**

- In `tafl.exe run`, tables share the results of their first steps only when the steps that run are
  stored the same. A table named instead of its id, or a parameter instead of its value, parts them,
  and `NOW()` and `RANDOM()` can then give such tables other values than the window does.
- A Ctrl+C in the first hundredths of a second, while Python itself starts, can still end with a
  traceback.
- Started without a console, the `python.exe` of a virtual environment and the `tafl.exe` that pip
  installs get a console window ([Set up the Windows Task Scheduler](#set-up-the-windows-task-scheduler)).
- A program that reads the lines of `tafl.exe run` can take the wrong table, no error, or only the
  first part of an error, in four rare cases: a table whose name starts with a space, a step of a
  plugin whose error has no words or starts with an empty line, and an error that names a table
  with a line break in its name, such as "Table '…' has an error" in a step that uses that table:
  the error's line ends at the line break, and the rest follows as a further line of the message.
  An error that names a column with a line break in its name (common in Excel headers written with
  Alt+Enter) gives such a program only the part before the line break too, because most errors
  show a column's name as it is, such as "Columns: column '…' not found". The messages about a
  column name that can't be used, and the two about the formats of single columns of
  **Export to Excel file**, show it on one line, a line break as ␊. A warning with such a name
  continues on a further, indented line, which doesn't mislead such a program.

**Plugins**

These limits concern only plugins: a column of unsigned 128-bit numbers beyond 2^127 − 1 stops a
subtraction in a formula; a choice whose options hold a whole number beyond 2^63 stops the settings
form; a program that a plugin starts loses its error output after the run; bytes of a plugin's error
output that are no UTF-8 change on their way through `tafl.exe run`; a thread of a plugin that writes
to the error output while Python ends can end the program with an error code; `tafl.exe catalog
--json` can lose or garble what a plugin writes after the JSON; and the summary of a step can show
the ids of tables in a plugin's list rows instead of their names.

## Keyboard shortcuts

| Where | Keys |
|---|---|
| Projects | Ctrl+N new project, Ctrl+O open, Ctrl+S save, Ctrl+Shift+S save as |
| Changes | Ctrl+Z undo, Ctrl+Y redo |
| Running | F5 run the project, Shift+F5 run this table, Ctrl+R reload data |
| Views | Ctrl+1 the tables, Ctrl+2 the project map |
| Find panel | Ctrl+Shift+F opens it with the cursor in the search field; F3 and Shift+F3 the next and previous result, from anywhere; in the search field, Enter the next result, ↓ to the results, Esc clears the field; in the results, ↑ and ↓ from result to result, Enter goes to the setting that matched, Esc back to the search field |
| Tables panel | F2 rename, Del delete |
| Steps panel | Ctrl+↑ and Ctrl+↓ move the step, Del delete it |
| Settings panel | Enter applies a text field; Ctrl+Enter applies a SQL field; in a formula field, Enter applies and Shift+Enter starts a new line |
| Formulas | `[` lists the columns, `{` the parameters, Ctrl+Space suggestions, F1 the formula functions, F2 the formula window |
| Formula window | Enter starts a new line, Ctrl+Enter applies, Esc cancels |
| Data panel | Ctrl+C copies the selected cells, Ctrl+A selects all |
| Filter pane | Enter applies the selected values |
| Data sheet | Ctrl+V paste at the selected cell, Ctrl+C copy, Ctrl+X cut, Del clear, Ctrl+Z undo, Ctrl+Y or Ctrl+Shift+Z redo, Ctrl+D fill down, Ctrl+R fill right, Ctrl+A select all, Ctrl+Space the whole columns of the selection, Shift+Space the whole rows, Ctrl+S **Add as table…** or **Save**; typing or F2 edits a cell |
| Cell of a data sheet | Enter applies and goes down, Tab goes right, Shift+Tab left, Shift+Enter starts a new line, Ctrl+Enter writes the text into all selected cells, Esc cancels |
| Project map | Ctrl+F find a table, Ctrl+G group the selected tables, 1–9 jump to a group, 0 show all, H show what the selected table uses and what uses it, F2 rename, Del delete, Esc clear the search, the selection and the highlight, Ctrl + mouse wheel zoom |
