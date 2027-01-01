# Desktop gateway maintenance reference

These files preserve the Hook and broker changes used by the existing macOS deployment. They are maintenance references, not a standalone gateway installer. The existing trusted deployment must supply the pinned runtime and manifest, sandbox vendor, document_gateway, and other supporting modules. Client executables are discovered locally; no personal paths or business data are bundled.

Run Hook tests with HOOK_PATH pointing to the installed desktop_hook.py. A copied reference directory alone cannot run the sandbox integration test. The generic application installer does not enable or trust these Hooks.

## Gateway 1.4.15 · engine 1.16.0

Repeated column names no longer stop a table: each is told apart by position (`金额（E列）`) and judged by
the written name. A masking rule by that name covers all of them; keeping one needs its letter.
Cases live in `test_gateway_1415.py`.

## Gateway 1.4.14 · engine 1.16.0

A first wide row made only of words, with figures right under it, is taken as the header without
asking, so item names such as 基本工资 or 合计 in later rows no longer compete with it. A later row
naming two known fields, numeric column names and two-level headers still ask. Cases live in
`test_gateway_1414.py`; tests can no longer open a native window.

## Gateway 1.4.13 · engine 1.16.0

Default change: figures (pay included), dates and fixed choices are kept, cell by cell, in columns the
gateway cannot name (`open_value`); names, departments, customers, employee and identity numbers are
still replaced, other text stays hidden, and columns whose header suggests an identifying number stay
hidden. `{"salary":"mask"}` restores the strict behaviour. `{"department":"keep"}` keeps department fields
(not columns such as 团队成员 or 部门经理) in tables. Cases live in `test_gateway_1413.py`.

## Gateway 1.4.12 · engine 1.16.0

Two tables stacked in one sheet are processed separately. A lower table naming at least two known fields
gets its own header; an unclear one is hidden whole and reported (`LOWER_TABLE_HIDDEN`). Column letters
and numbers that keep a column apply to the upper table only. Cases live in `test_gateway_1412.py`.

## Gateway 1.4.11 · engine 1.16.0

A message that ties a named person to pay or appraisal figures is stopped; general pay questions
pass, and a line saying "放行" sends it anyway. Images and text formats outside the business suffixes
are checked locally before `Read`, `view_image` or `cat`-like commands show them, and held when they
carry identifiers or named pay records (an image that cannot be checked is held). A later row made
mostly of figures no longer competes as an XLSX header. Both detectors favour precision: they are a
backstop, not a guarantee. Cases live in `test_gateway_1411.py`.

## Gateway 1.4.10 · engine 1.16.0

Only an affirmative "放行" opens an original, typed after the upload or beside the path. "不脱敏",
"已脱敏" and "空白模板" no longer open files: questions, negations and reported speech containing
them did. The release sentence is a closed vocabulary (`RELEASE_STATEMENT`), so an unknown word
keeps the file closed. A file the same message asks to anonymize stays closed, and a file introduced
after "另外／顺便／还有" does not share the earlier release. Column rules and the pasted-text prompt check are unchanged.

## Gateway 1.4.9 · engine 1.16.0

Hook decisions must hold under the system Python (3.9): `test_gateway_hook_interpreter.py`
runs it that way. A requested result that does not exist yet is not locked; once a file
appears there it is accepted only if the assistant's own call wrote it.

## Gateway 1.4.8 · engine 1.16.0

Withdraws the 1.4.6 rule that treated a not-yet-existing path as an output because of the wording
around it; such a path is protected again. The rest of 1.4.6 stands.

## Gateway 1.4.7 · engine 1.16.0

The deep scan masks an address that OCR split into spaced fragments. Cases live in `test_pii_identifiers.py`.

## Gateway 1.4.6 · engine 1.16.0

Files the assistant's own calls create are registered by digest, so naming them later does
not turn them into new originals. Isolated commands may create the new files they name.
`test_gateway_146_generated_files.py` covers both.

## Gateway 1.4.5 · engine 1.16.0

XLSX header detection fails closed: long cells are not field names, a header other than the first wide
row is confirmed locally, and `tables` selects sheets and header rows. Header errors report sheet ordinal,
row numbers and counts only. `test_header_selection_145.py` covers it.

## Gateway 1.4.4 · engine 1.16.0

Protection applies to files rather than to the whole conversation: unreleased originals,
private roots and unnamed business files stay closed, other work proceeds. Commands are
isolated only while an original is closed. Released originals are read-only and outward sending waits
while data is in hand. `test_gateway_144_file_protection.py` covers
the closed routes and what stays open.

Subagent calls follow the parent session's protection scope. Orca paste attachments are
released only when they hold no identifiers, do not look like personnel or pay data and
the prompt does not ask for protection. Sandboxed commands report a start failure
separately from their own exit code. `test_gateway_143_regressions.py` covers these.
Token-efficient Hook guidance and bounded prepared-result pagination are included.
`pii_identifiers.py` must be
installed with the other gateway modules; the engine carries its own copy in
`identifiers.py`, and `tests/test_identifiers.py` checks that both agree.

## Gateway 1.3.5 · engine 1.15.9

Explicit file release also accepts natural resume wording. Later mentions of the
same input keep its pinned approval; a new input remains protected. Code-only
maintenance starts a fresh scope even when its description quotes the prior
release failure. Failed data tasks, changed inputs and private displays remain
guarded. Hook commands and their client trust settings are unchanged.

The broker reports the gateway version independently of the engine version.
Keep the six gateway modules together, including the hash-pinned
`local_restore_excel.py`. Do not repoint a running client at an extracted ZIP.
A matching verified runtime, manifest and sandbox runtime are required for integration tests.

A successful anonymous input can support an explicit `*.outputs.json` manifest.
Only same-directory XLSX, PPTX and PNG outputs are eligible. The hook checks
the registered paths and file structure before recording digests. This check
does not establish that all content is anonymous. Private restoration stays
local and must never be sent back to a model.

Identity parsing failures report column letters and 1-based data-row positions
(up to 100 positions plus the total count), without original cell values.
Existing employee-ID authority and feedback sanitization require explicit selectors.
For synthetic tests use a temporary HOME, HOOK_PATH pointing to the isolated
desktop_hook.py, and run pytest in this folder with the matching environment.
Validate the installed broker separately with initialize, tools/list, prepare_file
and read_prepared. A running client may still be using the prior broker process.
