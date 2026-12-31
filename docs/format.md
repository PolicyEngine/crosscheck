# Crosscheck format, version 1

One run represents one engine at one version with one set of settings on one set of households. A store contains answers. Questions come from the caller. Comparisons exist only while reading.

## Layout and integrity

```text
manifest.json
runs/<id>/run.json
runs/<id>/answers.parquet
```

The manifest is a JSON object with `public` (true or false) and `files`, which is keyed by each other file's relative path with forward slashes. Each entry has `sha256` and `bytes`. A table also has `rows`. JSON keys are sorted. Parquet rows are sorted by the six key columns in the order below. With the same library versions, reordering the input preserves the stored bytes.

`create_store(path, *, public)` makes an empty store in a new or empty folder. `public` has no default and nothing changes it later. A public store refuses a run whose `publishable` is false. A private store takes both kinds.

`write_run(store, run, answers)` stages a whole directory, renames it into place and atomically replaces the manifest. Use a single writer. An identical run is left alone. Reusing an id for different answers or a different record raises. The same answers in other bytes, as another library version writes them, count as identical. A crash between the two renames can leave an unlisted directory. Writing the run again then says to remove it.

`list_runs(store)` returns sorted ids. `read_run(store, run_id)` verifies both files and returns a pair of a Run and a pandas DataFrame. `check_store(store)` raises for changed, missing or unlisted files, and for a run in a public store that isn't publishable. It reads every run to do so. A stray file such as `.DS_Store` counts as unlisted, because nobody has said whether it may be published.

## Run record

The frozen Run dataclass serializes to a JSON object. Use null for unknown optional fields. Never substitute guesses or empty strings.

| Field | Meaning |
| --- | --- |
| format | Always `crosscheck.run.v1` |
| id | Up to 120 lowercase ASCII letters, digits, dots, underscores or hyphens. Start with a letter or digit. Avoid trailing dots and reserved device names. |
| engine | Engine name |
| kind | `rules_engine`, `published` for figures from a file, `ai_model` or `ruling` for accepted answers |
| publishable | True or false, with no default: may these rows be made public? A run over licensed survey data is false, also when its ids are changed. |
| release | Stated version or null |
| build_date | Build day or null |
| packages | Package names mapped to version strings |
| case_set | Name shared by runs on the same households under the same ids. A new release of a set gets a new name. |
| law | Stated year or date of law as text, or null. This may differ from the answer period. |
| view | Tool's name for this setup or null |
| settings | Names mapped to JSON values for switches and inputs that depart from normal use |
| input_map | Name and version of the household input map or null |
| sources | List of file records with role, name, sha256 and bytes |
| rows | `all` or `partial` |
| rows_note | Required explanation for partial coverage, otherwise null |
| made_on | Source's production date or time, or null |
| note | Free text or null |

Source roles are `answers`, `households`, `engine`, `input_map`, `questions` and `other`. Give a file name or a path relative to the tool folder. Absolute paths, home references, drive letters and parent steps are refused. A source has no other fields. Any text in a run record is refused when it holds a path through a folder named Users, home, root, private, var, tmp, Volumes, mnt or opt, a drive letter, a network host or `~`. No pattern finds every path, so read a record before you publish it.

## Answer columns

The first six columns form a unique key. Every column is a string except value. Only the last four columns are nullable.

| Column | Meaning |
| --- | --- |
| case_id | Household id within the case set. Ids held as decimal numbers are refused, because 7.0 and 7 would be two households. |
| entity_type | person, tax_unit, spm_unit, benefit_unit, family, household or another lowercase name |
| entity_id | Unit id within the case. Use case_id when the case is the unit. |
| question | Question name |
| period | Year, year and month, or inclusive ISO date interval such as `2041-04-06/2042-04-05` |
| attempt | Attempt name, normally `1` for a single attempt |
| status | One of the five statuses below |
| value | Finite float64, with 1 for yes and 0 for no |
| reason | Explanation of an absent value |
| source_status | Tool's own status word verbatim |
| raw | Original text where the tool recorded a textual answer |

Only `answered` has a value. Use `no_answer` when the engine ran but gave nothing, `unreadable` for unusable output and `error` for engine failure. All three need a reason. Use `not_covered` when the engine does not calculate this question. Its reason is optional. If the source says nothing, omit the row.

## Question definitions

`check_questions(path)` reads a YAML mapping from question names to definitions. It returns the mapping or raises one error listing validation problems. Each definition includes all the following fields.

| Field | Contents |
| --- | --- |
| label and what | A plain label and one sentence defining the figure |
| entity_type and unit | Unit of observation and a three-letter currency code, yes_no, count or rate |
| includes and leaves_out | Two lists of phrases, either of which may be empty. No phrase is in both. |
| law | Citation or null |
| engines | Mapping from engine name to source and scope |

An engine's source names one output or lists several. Scope maps phrases from the two lists to `included`, `folded_in` (inseparable), `excluded` (calculated separately), `not_modeled` or `no_input`. A key written twice is an error. List only where the engine departs from the definition: an engine that says nothing about a phrase follows it. `scope_gaps(questions, question, engine_a, engine_b)` returns each thing that is in one engine's figure (`included` or `folded_in`) and not in the other's, with both treatments. An empty result means the two figures cover the same things, as far as the definitions say.

## Comparisons and rates

`compare(left, right, *, tolerance, relative=0.0, pick_left=None, pick_right=None, allow_partial=False)` takes two run and frame pairs. Require equal case sets, complete runs unless explicitly allowed, the same entity types and at least one shared period per shared question.

If a key before attempt has several attempts, supply a case-to-attempt mapping on that side. It settles the answers with several attempts and leaves the case's other answers alone. It must name an attempt that exists for every repeated answer. After that every key has one answer a side, so the two meet whatever their attempts are called. Both attempt names stay in the rows.

A Comparison has left and right Run records, rows for the union of keys and differences in law, view, settings and input_map. A law known on only one side gives `not known`. Side columns end in `_left` or `_right`. An absent row has null status. Difference is left minus right.

With two answers a and b, the outcome is `within` when
`abs(a - b) <= max(tolerance, relative * max(abs(a), abs(b)))`, otherwise `beyond`.
Give an absolute tolerance or a mapping covering every question. With just one answer the outcome is `left_only` or `right_only`. With none it is `neither`.

`tally(comparison, by=(), weights=None)` returns one count column per outcome overall or by group. Weights are a mapping or a pandas Series from case to a number of zero or more, and must cover every case. Sums have the prefix `weight_`. `share(tally, *, unanswered)` adds share and, where relevant, weight_share. Divide within by all outcomes for `counts_against` or by within plus beyond for `left_out`. A zero denominator gives null.

## Readers

`from_wide(frame, *, case_id, entity_type, entity_id, period, questions, missing)` uses column names for both ids, constants for type and period and a column-to-question mapping. Empty cells require a mapping by column or a function taking column and row, returning a status and reason pair. Missing instructions raise with the column and count. Keep one row per unit first.

Both readers take `case_set` and `publishable` from the caller. A file doesn't say which households it holds: a suite keeps its name when its cases change, and two releases can number different households alike. Nor does it say whether they may be published.

`read_axiom_report(path, *, case_set, publishable, entity_type=None, period=None)` returns a list of run and answer pairs together with a separate verdict table. It requires cases matching case_count, no dashboard_truncation, both values present as keys and a matching summary.comparison_count when stated, or else a matching sum of its match_count and mismatch_count. A left and right report whose cases have no `matches` must state one of these counts, since nothing else shows that it's whole. An engine named in `engines` that the reader can't read raises too. IncompleteReport has no override. Use validation_year as period, or supply the missing period. Conflicting periods raise, and so does a case whose validation_year, tax_year, fiscal_year or period lies in another year than the report's. A case's own month, or its interval that starts in the year, becomes the period of its answers, unless the caller's period is another month or interval, which raises. When the case gives only the year, the caller's month or interval counts. So does a case period in any other form. The verdict table names the period too. Supply an entity type or provide metadata.axiom_entity on each case.

Engine columns pair axiom with policyengine, taxsim or taxsim followed by an underscore and law year. Otherwise the law is validation_year when stated. Pair verdicts use axiom_vs_ followed by the engine key, or the case itself for two engines. A verdict without its engine raises. A report can omit verdicts. Left and right reports take engine names verbatim and read matches and mismatches. Side errors give error rows, with their text cut off where a local path begins, as PolicyBench's error text is. Null without an error gives no_answer, with the report's own reason if it states one. Other values must be numbers or booleans.

The verdict columns are case_id, question, period, left, right, match, tolerance and relative. Left and right name engines. The two tolerances are taken from the entry, else its concept, else the whole report. `tolerance` is null when the report states none. Only a fixed list of version, commit and date fields enters the run record. The release is null when a report states versions for two countries.

`read_policybench(folder, *, case_set, publishable, period)` returns one run per model from predictions.csv.gz and a ruling run from reference_outputs.csv and reference_readings.json. It preserves prediction text. Empty text gives no_answer with the supplied error or “the model gave no answer”. Nonfinite and nonnumeric text gives unreadable, and so does a number written with underscores.

Prefixes head_, spouse_, child followed by digits and an underscore, and dependent followed by digits and an underscore identify people. Use the prefix without its final underscore as entity id and replace it with person_ in the question. Other variables belong to the household, `head_start` among them.

For listed households join each row's readings with hyphens to name its attempt. Use its values in output order and repeat other CSV variables for every attempt. Unlisted households use attempt `1`. A listed household can also have an attempt called `1`. A household listed twice or without rows raises.
