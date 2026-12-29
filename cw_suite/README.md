# Cooling Water Management Suite

Tracks cooling water flow and heat transfer of the exchangers served by each cooling tower. It is a separate
app from the MED/RO suite: its own page, its own database, no shared code.

**No site data belongs in this repository.** Exchangers, tags and readings come from the workbooks uploaded in the app.

## Run it on a computer

    pip install -r cw_suite/requirements.txt
    streamlit run cw_suite/app.py

Data is then kept in `cw_suite/data/` on that computer (ignored by git).

## Put it online (Streamlit Cloud)

1. Create a new, empty Google Sheet named `CW_Suite_Database` and share it (Editor) with the service account's email.
2. On share.streamlit.io create a new app from this repository with main file `cw_suite/app.py`.
3. In the app's Secrets add the same `[gcp_service_account]` block the MED app uses and, **above it**:

       cw_password = "choose a strong password"
       cw_sheet_name = "CW_Suite_Database"

   The app will not open without a password once it is connected to a sheet.
4. Open **Upload**: first the survey workbooks, then the critical exchanger list.

## Files

| File | Purpose |
|---|---|
| `app.py` | Screens |
| `cw_import.py` | Reads the survey workbooks and the critical list |
| `cw_calc.py` | All calculations and the status rules |
| `cw_store.py` | Google Sheet or local file storage |
| `cw_report.py` | Word report |
| `tests/` | `python -m pytest cw_suite/tests` (made-up exchangers only) |
