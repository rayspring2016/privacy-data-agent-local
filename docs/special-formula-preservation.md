---
title: "Preserve special Excel formulas without leaking literals"
type: pattern
tags: [anonymization, xlsx, verification, formulas]
---

# Special Formula Preservation

v1.15.5, 2026-11-22. openpyxl represents array formulas as `ArrayFormula` objects and what-if data tables as `DataTableFormula` objects. Treating every formula cell as a string rejects legitimate workbooks; simply bypassing the check also skips masking literals inside arrays.

## Implementation

- Keep array type/range attributes separately, then inspect the array's formula text using existing identifier, literal and sheet-reference logic. This is not a new calculation engine.
- In calculation-preserving mode, sanitize saved results as before, then serialize formula text together with its attributes. Data-table attributes can be serialized without formula text.
- In ordinary mode, restore the array object before openpyxl saves it. Preserve existing ordinary-mode cache behavior and do not silently retain salary amounts.
- Apply the same rules during restoration. Preserve literal results that begin with `=` as text, not new formulas.
- Arrays intentionally frozen by the external-attribute policy must not regain their old external formula. Missing saved results still fail with the original sheet ordinal and cell coordinate.

The change is scoped to `workbook_anonymizer.py`, `restorer.py` and new regression coverage in `tests/test_special_formulas.py`.

## Validation

The new suite covers arrays, data-table metadata, normal/preserving-mode round trips, masked formula literals, missing caches, single/batch upload helpers, external attributes, array arithmetic and two-dimensional INDEX/MATCH. Native checks use LibreOffice in isolated profiles.

The reported real workbook was processed locally using the extracted v1.15.5 code. Formula declarations, retained numeric caches and existing errors were compared; an isolated recalculation of arrays using saved local dependencies matched before and after masking. Original bytes were unchanged. Source files, identifying paths, business values, detailed metrics and mappings remain only in ignored local validation output, not this repository or the release ZIP.

Final extracted-package checks: Python 3.12, 455 passed and 7 native scenarios skipped; Python 3.14 with native recalculation, 461 passed and 1 known dynamic-sheet-selector xfail. All 22 shipped Python modules match the code used for the local real-file check. The direct Streamlit entry point displayed v1.15.5 and processed the synthetic five-sheet array workbook in preservation mode without browser console errors. ZIP/source equality, version, integrity, checksum and private-artifact scans passed.

This does not certify a full external-source refresh, every modern spill function or Excel/WPS-specific behavior. Data-table serialization/caches are covered; its business calculation behavior is not native-certified. Previously documented dynamic sheet selectors remain a known limitation, not a newly passing test.

Commands:

```bash
python -m pytest tests/test_special_formulas.py -q
PDA_NATIVE_RECALC=1 python -m pytest tests/test_special_formulas.py -q
PDA_NATIVE_RECALC=1 python tools/verify_release.py
```

Related: [[formula-identifier-consistency]], [[external-attribute-values]], [[formula-qa-20261121]].
