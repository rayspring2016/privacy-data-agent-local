"""Identity integrity regressions from probing (synthetic data only; no real identity store)."""
import pandas as pd
import pytest

from privacy_data_agent.anonymizer import anonymize_dataframe
from privacy_data_agent.person_identity import IdentityReviewError


def run(rows):
    df = pd.DataFrame(rows, columns=['工号', '姓名', '部门'])
    return anonymize_dataframe(df, require_unique_people=True)


def test_same_employee_id_with_two_names_in_one_file_is_a_conflict():
    with pytest.raises(IdentityReviewError):
        run([['E021', '测试庚', '研发部'], ['E021', '测试辛', '研发部']])


def test_repeated_rows_of_one_person_still_share_a_token():
    out = run([['E021', '测试庚', '研发部'], ['E021', '测试庚', '研发部']])
    assert out.dataframe['姓名'].nunique() == 1


def test_same_name_different_ids_stay_distinct_people():
    out = run([['E031', '测试壬', '研发部'], ['E032', '测试壬', '研发部']])
    assert out.dataframe['姓名'].nunique() == 2


def test_leading_zero_ids_are_not_merged_with_numeric_ids():
    out = run([['00123', '测试癸', '研发部'], ['123', '测试子', '研发部']])
    assert out.dataframe['姓名'].nunique() == 2
