"""Identifiers embedded in free text (remarks, titles, comments, links) for every export path."""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache

from privacy_data_agent import identifiers
from privacy_data_agent.detectors import looks_like_chinese_name
from privacy_data_agent.models import EntityType

_KINDS = {"id_number": EntityType.ID_NUMBER, "bank_account": EntityType.BANK_ACCOUNT, "phone": EntityType.PHONE,
          "email": EntityType.EMAIL, "license_plate": EntityType.LICENSE_PLATE,
          "person": EntityType.EMPLOYEE, "salary": EntityType.SALARY}
_LABELED_NAME = re.compile(
    r"(?:姓名|联系人|负责人|对接人|经办人|审批人|申请人|候选人|收件人|制表人|填表人|客户经理)\s*[:：]\s*([一-龥]{2,4})")
_WORTH_SCANNING = re.compile(r"\d{3}|[@＠:：=＝]|[A-Za-z]{2}|[０-９]|[路街弄巷][^\n]*\d")


@lru_cache(maxsize=50_000)
def _spans(text: str, deep: bool, salary: bool) -> tuple[tuple[int, int, EntityType, str], ...]:
    return tuple((start, end, _KINDS.get(kind, EntityType.CUSTOMER), text[start:end])
                 for start, end, kind, _ in identifiers.find(text, deep=deep, salary=salary))


def _worth_scanning(text: str, salary: bool) -> bool:
    return bool(_WORTH_SCANNING.search(text) or (salary and re.search(r"\d", text)))


def identifier_spans(text: str, deep: bool = True, salary: bool = True) -> list[tuple[int, int, EntityType, str]]:
    return list(_spans(text, deep, salary)) if _worth_scanning(text, salary) else []


def mask_cell_text(text: str, state, deep: bool = True, salary: bool = False) -> str:
    """Mask identifiers inside one cell. Existing tokens and all other wording stay untouched."""
    if not isinstance(text, str) or not _worth_scanning(text, salary):
        return text
    spans = [span for span in identifier_spans(text, deep, salary)
             # “产品·基础版” is ordinary table wording; names with a middle dot are only assumed in documents.
             if not (span[2] == EntityType.EMPLOYEE and re.search(r"[·•]", span[3]))]
    if deep:
        for match in _LABELED_NAME.finditer(text):
            start, end = match.span(1)
            if looks_like_chinese_name(match.group(1)) and not any(start < b and a < end for a, b, *_ in spans):
                spans.append((start, end, EntityType.EMPLOYEE, match.group(1)))
    parts, cursor = [], 0
    for start, end, kind, original in sorted(spans):
        key = None
        if kind == EntityType.EMPLOYEE and state.require_unique_people:
            # A name mentioned in passing has no verified identity: mask it, never merge it with a person.
            key = "mention:" + hashlib.sha256(original.encode()).hexdigest()
        parts += [text[cursor:start], state.token_for(kind, original, identity_key=key)]
        cursor = end
    return "".join([*parts, text[cursor:]])
