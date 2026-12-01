# The catalog: what this Tafl can run, for programs

`tafl catalog --json` describes every action, setting, connection type and formula function of
this Tafl, with the plugins it loads. Programs that write or check project files read it, for
example an editor or a script that makes projects. The catalog is made from the same
declarations that the app builds its settings forms from. Tafl's own check of a step has the
last word: some of what it checks, the catalog can't express (see
[the schema of the settings](#the-schema-of-the-settings-settings_schema)).

## The command

| Command | Output |
|---|---|
| `tafl catalog` | a readable list: actions by category, with their settings |
| `tafl catalog --json` | the catalog as JSON on stdout; messages go to stderr, and so does what plugins write to stdout (see below) |
| `tafl --plugins FOLDER catalog --json` | also the actions of the plugins in FOLDER |

In the Windows download, write `tafl.exe`. The catalog lists what `tafl run` would load: the
built-in plugins, the folders in `TAFL_PLUGINS`, `%APPDATA%\Tafl\plugins` and the folders given
with `--plugins`.

With `--json`, what plugins write to stdout goes to stderr, from the moment they start to load
until the program ends (a thread of a plugin can still write after the JSON): with `print`,
`sys.stdout`, `sys.__stdout__`, file descriptor 1, the standard output handle of Windows, C code
that uses the C runtime of Python, and programs that a plugin starts. C code with a C runtime of
its own is not covered. A program that reads stdout must also read stderr at the same time (as
`subprocess.run` of Python does with `capture_output=True`), or send stderr to a file or to
`NUL`: otherwise a plugin that writes much while it loads can make both programs wait for each
other.

The JSON has only ASCII characters: other characters are written as `\uXXXX` escapes (for
example `\u2192` for →). Every JSON reader turns them back. Without them, a Windows pipe
could change such characters into `?` without a message.

Exit codes: 0 done; 1 a plugin failed to load, or an action or connection type of a plugin can't
be described (the catalog is printed all the same, without that action, and the plugin's entry
has the error); 2 the command line can't be used. A reader may close the pipe before the end,
e.g. when it needs only the start: the command then ends without a message, with the same exit
code.

## Versions

`format_version` is a text `"major.minor"`, now `"1.0"`.

- A new **minor** version only adds: new keys, new kinds of settings, new values in a list of
  values. A reader made for 1.0 can read 1.1.
- A new **major** version changes or removes something that a reader may use.

Rules for readers:

1. Ignore keys that you don't know.
2. Stop with a message when the major version is one that you don't know.
3. Expect setting kinds that you don't know (from plugins or a later minor version): such a
   setting has only the common fields (see below). Write its default, or leave it out.

The format of the project files has its own version (`project_file` in the catalog).

## Top level

| Key | Content |
|---|---|
| `format` | `"tafl-catalog"` |
| `format_version` | `"1.0"` |
| `app` | `name`, `version` (of Tafl), `plugin_api` (the version of the plugin API) |
| `project_file` | `format` and `format_version` of the project files this Tafl writes: `"tafl-project"`, `1` |
| `plugins` | one entry per plugin: `name`, `builtin`, `path` (`null` for a built-in one), `actions`, `connection_types` (their ids), `errors` (texts: why it failed to load, or why one of its actions or connection types can't be described, which is then left out; empty when all is well) |
| `actions` | one entry per action, sorted by id |
| `connection_types` | one entry per database type, sorted by id |
| `functions` | the functions and operators of formulas, in the order of the app's function list |

## Actions

| Key | Content |
|---|---|
| `id` | what a step stores in `"action"`, e.g. `"csv.import"` |
| `name` | the name in the app, e.g. `"Import CSV / text files"` |
| `category` | the group in the app's menu: Import, Rows, Columns, Calculate, Text, Combine, Export, Files |
| `kind` | `source` (makes the table; always the first step), `transform` (table in, table out), `export` (writes the table somewhere; the table passes through), `command` (does something else outside the project, e.g. with files or SQL; the table passes through) |
| `side_effects` | `true` for exports and commands: they change things outside the project and run only in a full run, never in a preview |
| `version` | the version of the action's settings: a step stores it in `"version"` |
| `plugin` | the plugin that provides it |
| `help` | what it does, as the app shows it: plain text, paragraphs separated by an empty line |
| `settings` | the settings, in the order of the form in the app |
| `adds_columns` | columns with fixed names that a step adds to its table (see below) |
| `settings_schema` | a JSON Schema of a step's `"params"` (see below) |

## Settings

Fields of every setting:

| Key | Content |
|---|---|
| `key` | the name under which a step stores the value in `"params"` |
| `kind` | what the value is (table below) |
| `label` | the label in the app |
| `required` | `true`: the setting needs a value when it is shown |
| `default` | the value that a step has when it doesn't store the setting (the app starts a new step with these values; a list without rows gets `min_items` rows of its fields' defaults there) |
| `help` | an explanation, or `""` |
| `visible_if` | `null` (always shown), or when it is shown (see below) |

Kinds, the value a step stores, and the fields that only this kind has:

| `kind` | Stored value | More fields |
|---|---|---|
| `text` | a text | `multiline`, `placeholder` |
| `code` | a text, e.g. a SQL query | `multiline`, `placeholder`, `language` (`"sql"`) |
| `expression` | a formula (text) | `multiline`, `placeholder`, `condition`, `creates` |
| `int` | a whole number | `min`, `max` (`null`: no limit) |
| `float` | a number | `min`, `max` |
| `bool` | `true` or `false` | |
| `choice` | the `value` of one of the options, never its label | `options`: `[{"value", "label"}]` |
| `column` | a column name, exactly as it is (no patterns) | `column_source` |
| `columns` | a list of column names | `column_source` |
| `file` | a path; a relative path starts at the project's folder | `file_mode` (`"open"`: must exist, `"save"`), `file_filter` |
| `folder` | a path | |
| `table` | the **id** of another table of the project; write the id (Tafl also finds a table by its name, unless the name looks like an id: `t` and digits) | |
| `tables` | a list of table ids (or names, as for `table`) | |
| `connection` | the **name** of a connection of the project | `connection_types`: the allowed type ids (empty: any) |
| `list` | a list of rows; each row is an object with the `fields` | `fields` (settings, in the same form), `min_items` (the rows it needs at least) |

- `condition` (expression): `true` when the formula must give true or false for each row.
- `creates` (expression in a list): the key of the field in the same row that names the
  column the formula makes; later rows can use that column. `null` otherwise.
- `column_source`: `"input"` for a column of the step's input table; any other value is the
  key of the `table` setting whose table the column belongs to (e.g. the other table of a
  merge).

Plugins may declare values that JSON can't hold; the catalog writes them so that every reader
can read them. A number that is not finite (NaN, infinity) is `null`: a `min` or `max` that is
not finite is `null` (no limit) and not in the schema. A text with half of a character (a lone
surrogate) has U+FFFD in its place. A tuple is a list, and any other value is its text. A
plugin's own class of setting whose `kind` is one of the kinds above has the fields of that
kind. A field that its class doesn't have is empty (`[]`, `""`, `false`, `null` or `0`), except
two that can't be empty: `column_source` is `"input"` and `file_mode` is `"open"`, the defaults
of Tafl's own classes. A choice without options takes any value in the schema, and a row of a
list without `fields` any object.

**`visible_if`** is an object: setting key → list of values. The setting is shown, and checked,
only when each of these settings has one of the listed values. Compare with the value the step
stores, or with the default when it stores none. In a list, the keys are fields of the same
row. Example: `{"source": ["folder"]}`: shown only when "Read" is "All files in a folder". A
setting that is not shown keeps the value the step stores, and Tafl doesn't check it.

**Project parameters** (`{Name}`) can be used in the settings of the kinds text, code,
expression, file, folder, column and columns, also in lists. Tafl fills them in before the step
runs. Settings of the other kinds take no parameters.

## Columns that a step adds: `adds_columns`

A list of `{"name", "type", "when"}`:

- `type`: one of the type names of Change type: `text`, `integer`, `number`, `date`,
  `datetime`, `boolean`.
- `when`: `null` (always), or the settings that switch the column on, in the form of
  `visible_if`.

The imports of CSV, Excel and Parquet files put File, Path and Sheet before the columns of the
data, in this order, when they are switched on. If the data has a column with the same name
already, the added column gets another name: `File (source)`. "Files in a folder" makes a table
with exactly its seven columns, in the order listed. Columns whose names come from settings
(e.g. the new column of Number rows) or from the data (e.g. Pivot) are not listed.

## The schema of the settings: `settings_schema`

A JSON Schema (draft 2020-12) of a step's `"params"` object, made from the settings: the type of
each value, the values of choices, `min` and `max`, the rows of lists, and the settings that a
step must always store (`required`): those that are required, always shown and empty by
default, and the lists that need more rows than they have by default. A setting that is required
and always shown can't be empty: a text needs at least one character (`minLength`), a list of
columns or tables at least one item (`minItems`), also in the rows of lists. Unknown keys are not
allowed, so a misspelled key is found before Tafl runs the step: Tafl itself would run it with a
warning, and the setting would have its default. Keys that start with `_` are allowed, also in
the rows of lists: Tafl uses them for its own marks, and gives no warning about them.

The schema does not contain `visible_if`. Some settings are required only when another setting
has a certain value, e.g. File when Read is "One file". `required` and `visible_if` in the
settings say this, and Tafl's own check reports what is missing. The schema has no
`if`/`then`/`else`, because some programs that make output fit a schema skip these without a
message.

Where the schema and Tafl's own check of a step differ:

- A setting that is required only after a choice: the schema takes it empty or missing, Tafl
  reports it.
- An unknown key: the schema refuses it, Tafl runs the step with a warning.
- A value of another JSON type, e.g. `"5"` for a whole number or `null`: the schema refuses it,
  Tafl converts some such values (`null` gives the default) and reports the others. A setting of
  the kind `bool` takes the texts `"true"`, `"yes"`, `"1"` and `"false"`, `"no"`, `"0"` (in any
  case, with spaces around them) and the numbers 1 and 0; `null` and `""` give the default; any
  other value stops the step when the step shows the setting: "First row has the column names:
  "maybe" is not true or false".
- The value of a setting that the step doesn't show: the schema checks it as any other, Tafl
  doesn't check it.
- Names that only the project and the data can confirm: a column (kinds `column` and `columns`)
  must be in the step's input table, or in the table chosen in the setting that `column_source`
  names; a table (`table`, `tables`) must be in the project; a connection must be defined in the
  project (in any case of letters). The schema takes any name, Tafl reports one that is not
  there.
- Some actions also check combinations of settings that the catalog can't express, and Tafl's
  own check reports them:
  - **Check data**: at least one check; in a "between" row, the first number must not be bigger
    than the second.
  - **Copy files**, **Move files** and **Delete files**: "All files this table's import read"
    needs a table whose first step is an import of all files in a folder.
  - **Export to Excel file**: a column can't have two different formats in the rows of the
    formats for single columns (the same format twice counts once).
  - **Pivot**: the row keys can't include the column of the names or of the values.
  - **Rename columns**: a column can't have two different new names in its rows (the same new
    name twice counts once).
  - **Unpivot**: the two new columns need names that are not only spaces, and different ones.

The schemas use only these keywords: `$schema`, `type`, `properties`, `patternProperties`,
`additionalProperties`, `required`, `enum`, `items`, `minItems`, `minLength`, `minimum` and
`maximum`.

## Connection types

`id` (what a connection stores in `"type"`), `name`, `plugin`, and `settings` in the form of an
action's settings. A key in a connection's `"settings"` that no setting of its type has gets a
warning on each step that uses the connection, and has no effect; keys that start with `_` are
Tafl's own.

## Functions

| Key | Content |
|---|---|
| `name` | e.g. `"IIF"`, or the operators of one entry, e.g. `"= <> < > <= >="` |
| `category` | Conditions, Operators, Text, Numbers, Dates, Conversion, Groups and order, More from DuckDB |
| `syntax` | how it is written, e.g. `"IIF(condition, if_true, if_false)"` |
| `summary` | what it gives, one sentence |
| `note` | more about it, or `""` |
| `example` | a formula that works, e.g. `"IIF([Amount] > 1000, 'big', 'small')"`, or `""` |
| `aliases` | other names that work too |
| `instead_of` | names from SQL Server or spreadsheets that don't work in formulas, where this one does the job |
| `curated` | `true`: described by Tafl, with a tested example; `false`: one of DuckDB's other functions, with DuckDB's description |

In formulas, columns are written in brackets (`[Amount]`) and texts in single quotes. The
functions of DuckDB depend on the DuckDB version that the Tafl program includes.

## A step in a project file

```json
{"id": "s4", "action": "csv.import", "version": 3, "params": {"file": "data/orders.csv"}}
```

- `action`: the action's `id`; `version`: its `version`. A step without `"version"` counts as
  version 1, and Tafl converts its settings from version 1.
- `params`: the settings that differ from the defaults (or all of them). A key that no setting
  has gets a warning on the step and has no effect. So does a row of a list that is not an
  object: the step gets a row with the defaults there.
- Optional: `"enabled": false` turns a step off; `"note"` is a text. `"enabled"` of a step or a
  table is read as a setting of the kind `bool`: `"false"`, `"no"` and `"0"` turn it off too,
  `null` and `""` leave it on, and any other value stops the step with "Step is on: "maybe" is
  not true or false" (a table stops at its first step with "Table is on: …").
- A step's `id` can be left out: Tafl gives the step one when it opens the file. A table has an
  `id` and a `name`; settings of the kinds table and tables store the id. Tafl also finds a table
  by its name there, in upper or lower case, when the name doesn't look like an id (`t` and
  digits, e.g. `t3`); programs that write projects should store the id. Ids are unique in
  the whole project (groups, tables and steps): when two share one, the first keeps it and Tafl
  gives the other a new id, so a setting then names the first one.

## Example

The action "Import CSV / text files", shortened (`...`):

```json
{
 "id": "csv.import",
 "name": "Import CSV / text files",
 "category": "Import",
 "kind": "source",
 "side_effects": false,
 "version": 3,
 "plugin": "csv_files",
 "help": "Reads a delimited text file (CSV, TXT, TSV), or all such files of a folder (and its subfolders) into one table: daily exports, for example.\n\n...",
 "settings": [
  {"key": "source", "kind": "choice", "label": "Read", "required": false, "default": "file",
   "help": "", "visible_if": null,
   "options": [{"value": "file", "label": "One file"},
               {"value": "folder", "label": "All files in a folder"}]},
  {"key": "file", "kind": "file", "label": "File", "required": true, "default": "", "help": "",
   "visible_if": {"source": ["file"]},
   "file_mode": "open", "file_filter": "Text files (*.csv *.txt *.tsv);;All files (*.*)"},
  {"key": "file_column", "kind": "bool", "label": "Add a column with the file name",
   "required": false, "default": true, "help": "", "visible_if": {"source": ["folder"]}},
  {"key": "skip_lines", "kind": "int", "label": "Skip lines at the top", "required": false,
   "default": 0, "help": "", "visible_if": null, "min": 0, "max": null},
  "..."
 ],
 "adds_columns": [
  {"name": "File", "type": "text", "when": {"source": ["folder"], "file_column": [true]}},
  {"name": "Path", "type": "text", "when": {"source": ["folder"], "path_column": [true]}}
 ],
 "settings_schema": {
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
   "source": {"enum": ["file", "folder"]},
   "file": {"type": "string"},
   "file_column": {"type": "boolean"},
   "skip_lines": {"type": "integer", "minimum": 0},
   "...": {}
  },
  "patternProperties": {"^_": {}},
  "additionalProperties": false
 }
}
```
