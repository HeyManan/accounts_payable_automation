"""Reference data models: one model per master data tab, plus one bill-history row.

Filled by Task 3 (reference loader) from Hillpointe_Master_Data.xlsx and
Previously_Entered_Bills.xlsx. Read by Tasks 6-11 (matching, rules, dedupe, coding, outputs).

Loader contract: Excel returns floats for numbers, so the loader converts them with
Decimal(str(value)) before building these models (floats are rejected here). Blank cells
become None. Y/N columns become booleans. Values are kept as the workbook spells them.
"""

from __future__ import annotations

from datetime import date

from pydantic import Field, model_validator

from ap_automation.models.types import DataModel, Fraction, Last4, Money


class Entity(DataModel):
    """Entities tab: one legal entity. entity_id is the Intacct LOCATION_ID.

    Filled by Task 3. Read by Task 6 (bill-to check, posting entity) and Task 9 (coding).
    """

    entity_id: str
    legal_name: str
    role: str | None = None
    entity_type: str | None = None
    ap_system: str | None = None


class Project(DataModel):
    """Projects tab: one project or community.

    Filled by Task 3. Read by Task 6 (category from status, posting entity), Task 9 (coding)
    and approvals (approver).
    """

    project_id: str  # text: keeps leading zeros; 6 or 7 digits depending on state
    name: str
    state: str | None = None
    owner_entity: str
    ap_posting_entity: str
    status: str  # e.g. "Active Construction"; mapped to a category by rules.yaml
    ap_system: str | None = None
    approver: str | None = None


class Department(DataModel):
    """Departments tab: one Intacct DEPARTMENT_ID.

    Filled by Task 3. Read by Task 9 (coding) to validate department IDs.
    """

    department_id: str
    name: str
    primary_entity: str | None = None


class IntacctGLAccount(DataModel):
    """GL_Intacct tab: one Sage Intacct account (or account range such as 25000-25120).

    Filled by Task 3. Read by Task 9 (coding) to validate ACCT_NO.
    """

    acct_no: str  # as written in the workbook; may be a range "25000-25120"
    name: str
    account_type: str | None = None
    system: str | None = None
    usage_notes: str | None = None


class EntrataGLAccount(DataModel):
    """GL_Entrata tab: one Entrata property account.

    Filled by Task 3. Read by Task 9 (coding) for Entrata handoff rows.
    """

    gl_account: str  # e.g. "6200-0055"
    name: str


class CostCode(DataModel):
    """Cost_Codes tab: one HPC job cost code and the cost types allowed with it.

    Filled by Task 3. Read by Task 7 (rules) and Task 9 (coding) to validate TASK_ID.
    """

    cost_code: str  # text: keeps leading zeros, e.g. "01310"
    description: str
    allowed_cost_types: list[str] = Field(min_length=1)


class CostType(DataModel):
    """Cost_Types tab: one cost type and the COGS account it posts to.

    Filled by Task 3. Read by Task 9 (coding): ACCT_NO comes from the cost type (Policy §3).
    """

    cost_type_id: str  # e.g. "S"
    description: str
    cogs_account: str  # e.g. "51000"


class Vendor(DataModel):
    """Vendors tab: one vendor master record (active or inactive).

    Filled by Task 3. Read by Task 6 (vendor match), Task 7 (status, COI, lien waiver, bank and
    contact checks), Task 9 (terms, default GL, owner dept).

    The vendor master has no email column today, so `email` is None unless one is added.
    `coi_expiration` is None when the cell is not a date; the cell text (e.g. "N/A") is then
    kept in `coi_note` so a rule can tell "not applicable" from "missing".
    """

    vendor_id: str
    name: str
    status: str  # e.g. "Active" / "Inactive", as in the workbook
    vendor_type: str | None = None
    is_1099: bool | None = None
    terms: str | None = None  # e.g. "Net 30"
    remit_address: str | None = None
    phone: str | None = None
    email: str | None = None
    bank_last4: Last4 | None = None
    coi_expiration: date | None = None
    coi_note: str | None = None
    w9_on_file: bool | None = None
    lien_waiver_required: bool | None = None  # None = unknown; a rule must hold, not assume
    default_gl: str | None = None
    owner_dept: str | None = None
    notes: str | None = None


class Period(DataModel):
    """Periods tab: one Intacct accounting period and its status.

    Filled by Task 3 (parses "October 2026" into start and end dates). Read by Task 9
    (GL_POSTING_DATE, Policy §7).
    """

    label: str  # as written, e.g. "October 2026"
    start_date: date
    end_date: date
    status: str  # e.g. "Open", "Closed", "Future", as in the workbook

    @model_validator(mode="after")
    def _ordered(self) -> Period:
        if self.end_date < self.start_date:
            raise ValueError("end_date is before start_date")
        return self


class AllocationShare(DataModel):
    """Allocation_Table tab: one entity's share of shared corporate software.

    Filled by Task 3 (the Total row is not a share). Read by Task 9 (coding, Policy §2).
    """

    entity_id: str
    fraction: Fraction  # 0.40 = 40%


class HistoryBill(DataModel):
    """Bill_History tab: one bill already entered in Sage Intacct or Entrata (header level).

    Filled by Task 3. Read by Task 7 (previous certificates, PO billed to date) and Task 8
    (duplicates). `bill_no` is as keyed in the ERP, which may differ in format from the
    vendor's printed number.
    """

    record_id: str  # "Record" column, e.g. "AP-260917"
    system: str
    vendor_id: str
    vendor_name: str
    bill_no: str
    doc_type: str  # as in the history, e.g. "Bill", "Invoice"
    bill_date: date
    entity: str  # entity ID or "Multiple" for allocated bills
    project_id: str | None = None
    task_id: str | None = None
    cost_type_id: str | None = None
    primary_gl: str
    reference: str | None = None
    gross_amount: Money
    retainage: Money  # negative when withheld
    bill_total: Money
    status: str
    entered_on: date


class ReferenceData(DataModel):
    """Everything Task 3 loads, keyed by ID for lookups.

    Filled by Task 3. Read by Tasks 6-11. Dict keys must equal the record's own ID.
    `vendors` includes inactive records; rules decide which may be used.
    """

    entities: dict[str, Entity]
    projects: dict[str, Project]
    departments: dict[str, Department]
    gl_intacct: dict[str, IntacctGLAccount]
    gl_entrata: dict[str, EntrataGLAccount]
    cost_codes: dict[str, CostCode]
    cost_types: dict[str, CostType]
    vendors: dict[str, Vendor]
    allocation: list[AllocationShare]
    periods: list[Period]
    history: list[HistoryBill]

    @model_validator(mode="after")
    def _keys_match_ids(self) -> ReferenceData:
        id_field = {
            "entities": "entity_id",
            "projects": "project_id",
            "departments": "department_id",
            "gl_intacct": "acct_no",
            "gl_entrata": "gl_account",
            "cost_codes": "cost_code",
            "cost_types": "cost_type_id",
            "vendors": "vendor_id",
        }
        for name, attr in id_field.items():
            for key, record in getattr(self, name).items():
                if key != getattr(record, attr):
                    raise ValueError(f"{name}: key {key!r} does not match {attr} of its record")
        return self
